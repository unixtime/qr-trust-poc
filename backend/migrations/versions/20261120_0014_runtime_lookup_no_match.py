"""Retain a completed lookup with no match as distinct runtime evidence."""

from alembic import op

revision = "20261120_0014"
down_revision = "20261120_0013"
branch_labels = None
depends_on = None


# Redefine the function in place to retain its existing owner and execute grants.
_PUBLISH_FUNCTION = r"""
        create or replace function qr_trust.publish_runtime_collector_observation(
          p_root text, p_authority text, p_issuer text, p_policy text,
          p_provider text, p_destination text, p_endpoint text, p_canonical_body text
        ) returns text
        language plpgsql security definer
        set search_path = pg_catalog, pg_temp
        as $function$
        declare
          target record;
          body jsonb;
          scope jsonb;
          verdict text;
          response_status text;
          observed_at timestamptz;
          expires_at timestamptz;
          content_hash text;
          computed_artifact_id text;
          computed_event_id text;
          replay_event_id text;
        begin
          select * into strict target from qr_trust.runtime_collector_target(
            p_root, p_authority, p_issuer, p_policy, p_provider, p_destination
          );
          if target.base_url is distinct from p_endpoint or p_canonical_body is null
             or octet_length(p_canonical_body) not between 1 and 8192 then
            raise exception 'Runtime collector endpoint or body is outside the authorized target';
          end if;

          body := p_canonical_body::jsonb;
          verdict := body->>'verdict';
          response_status := body#>>'{provider,response_status}';
          scope := jsonb_build_object(
            'root_program_id', p_root, 'delegated_authority_id', p_authority,
            'issuer_id', p_issuer, 'destination_policy_id', p_policy
          );
          if verdict is null or verdict not in ('clear', 'risky', 'blocked', 'unavailable')
             or response_status is null
             or response_status not in ('usable', 'timeout', 'auth_failed', 'malformed', 'unavailable'/* no-match status */)
             or (response_status = 'usable') is distinct from (verdict <> 'unavailable')
             or coalesce(body->>'observation_id', '') !~ '^runtime_observation_[0-9a-f]{64}$'
             or coalesce(body->>'risk_score', '') !~ '^(100|[0-9]{1,2})$'
             or coalesce(body->>'observed_at', '') !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$'
             or coalesce(body->>'expires_at', '') !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3}Z$' then
            raise exception 'Runtime collector observation has invalid fields';
          end if;
          observed_at := (body->>'observed_at')::timestamptz;
          expires_at := (body->>'expires_at')::timestamptz;
          if observed_at > statement_timestamp()
             or expires_at <= observed_at
             or expires_at > observed_at + make_interval(secs => target.verdict_ttl_seconds)
             or observed_at < statement_timestamp() - make_interval(secs => target.verdict_ttl_seconds)
             or (response_status = 'usable' and expires_at <= statement_timestamp()) then
            raise exception 'Runtime collector observation is outside its permitted freshness window';
          end if;

          if body is distinct from jsonb_build_object(
            'artifact_type', 'runtime_safety_observation', 'schema_version', '0.1',
            'observation_id', body->>'observation_id', 'observed_at', body->>'observed_at',
            'expires_at', body->>'expires_at', 'governance', scope,
            'provider', jsonb_build_object(
              'provider_id', p_provider, 'provider_kind', 'reputation_provider',
              'provider_version', 'http-1', 'response_status', response_status,
              'checked_at', body->>'observed_at'
            ),
            'destination', jsonb_build_object(
              'destination_host', target.destination_host, 'destination_url', target.url,
              'final_host', target.destination_host, 'final_url', target.url,
              'fingerprint', left(target.destination_host,3) || '...' || right(target.destination_host,3)
                             || '.' || regexp_replace(target.destination_host,'^.*[.]',''),
              'observed_redirect_hops', 0, 'https_status', 'valid'
            ),
            'verdict', verdict, 'risk_score', (body->>'risk_score')::int,
            'reason_codes', jsonb_build_array('runtime_provider_' ||
              case when response_status = 'usable' then verdict else response_status end),
            'privacy', jsonb_build_object(
              'payload_disclosure', 'normalized_url', 'user_data_disclosure', 'none',
              'raw_provider_payload_retained', false
            ),
            'decision_role', jsonb_build_object(
              'source_of_truth', false,
              'scanner_visible_impact', case verdict
                when 'blocked' then 'may_block_to_red'
                when 'clear' then 'may_support_green_when_prior_layers_pass'
                else 'may_downgrade_to_orange'
              end,
              'operator_note',
              'Runtime observations can downgrade or block scanner-visible decisions, but cannot establish issuer legitimacy or destination binding by themselves.'
            )
          ) then
            raise exception 'Runtime collector observation does not match its authorized target or shape';
          end if;

          content_hash := 'sha256:' || encode(sha256(convert_to(p_canonical_body,'UTF8')),'hex');
          -- Honor receipts issued by the previous collector for an identical body.
          select o.event_id into replay_event_id
          from qr_trust.event_outbox o
          where o.event_id = 'evt_' || (body->>'observation_id')
            and o.event_type = 'runtime.verdict.observed'
            and o.artifact_hash = content_hash;
          if replay_event_id is not null then return replay_event_id; end if;
          computed_artifact_id := 'artifact:runtime-observation:' || substr(content_hash,8);
          computed_event_id := 'evt_runtime_observation_' || substr(content_hash,8);

          insert into qr_trust.published_artifacts (
            artifact_id, artifact_type, root_program_id, delegated_authority_id, issuer_id,
            destination_policy_id, canonical_json, artifact_hash, version, publication_status
          ) values (
            computed_artifact_id, 'runtime_safety_observation', p_root, p_authority, p_issuer,
            p_policy, body, content_hash, 1, 'published'
          ) on conflict do nothing;

          insert into qr_trust.event_outbox (
            event_id, event_type, aggregate_type, aggregate_id, artifact_id, artifact_hash,
            root_program_id, delegated_authority_id, issuer_id, destination_policy_id, payload
          ) values (
            computed_event_id, 'runtime.verdict.observed', 'runtime', p_policy,
            computed_artifact_id, content_hash,
            p_root, p_authority, p_issuer, p_policy,
            jsonb_build_object('envelope', scope || jsonb_build_object(
              'event_id', computed_event_id, 'type', 'runtime.verdict.observed',
              'occurred_at', body->>'observed_at', 'artifact_id', computed_artifact_id,
              'artifact_hash', content_hash, 'version', 1
            ))
          ) on conflict do nothing;
          return computed_event_id;
        end
        $function$
"""


def _install(*, allow_no_match: bool) -> None:
    extra_status = ", 'no_match'" if allow_no_match else ""
    op.execute(_PUBLISH_FUNCTION.replace("/* no-match status */", extra_status))


def upgrade() -> None:
    _install(allow_no_match=True)


def downgrade() -> None:
    op.execute("lock table qr_trust.runtime_collector_bindings in access exclusive mode")
    op.execute("lock table qr_trust.published_artifacts, qr_trust.runtime_observations in share mode")
    op.execute("""
        do $$
        begin
          if exists (
            select 1 from qr_trust.published_artifacts
            where artifact_type = 'runtime_safety_observation'
              and canonical_json#>>'{provider,response_status}' = 'no_match'
          ) or exists (
            select 1 from qr_trust.runtime_observations
            where provider_response_status = 'no_match'
          ) then
            raise exception 'Runtime no-match evidence must be retained for downgrade';
          end if;
        end $$
    """)
    _install(allow_no_match=False)
