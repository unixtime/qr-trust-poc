"""Expose scoped runtime evidence collection without table grants."""

from alembic import op

revision = "20261120_0012"
down_revision = "20261120_0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("""
        create table qr_trust.runtime_collector_bindings (
          collector_role_oid oid not null,
          root_program_id text not null,
          delegated_authority_id text not null,
          issuer_id text not null,
          destination_policy_id text not null,
          provider_id text not null references qr_trust.runtime_safety_providers,
          destination_id text not null,
          provider_endpoint text not null,
          policy_url text not null,
          destination_url text not null,
          destination_host text not null,
          primary key (
            collector_role_oid, root_program_id, delegated_authority_id, issuer_id,
            destination_policy_id, provider_id, destination_id
          ),
          foreign key (root_program_id, delegated_authority_id, issuer_id, destination_policy_id)
            references qr_trust.destination_policies
        )
    """)
    op.execute("""
        create function qr_trust.runtime_collector_target(
          text, text, text, text, text, text
        ) returns table (
          base_url text, verdict_ttl_seconds integer,
          policy_url text, url text, destination_host text
        )
        language sql security definer
        set search_path = pg_catalog, pg_temp
        as $function$
          select p.base_url, p.verdict_ttl_seconds,
                 b.policy_url, b.destination_url, b.destination_host
          from qr_trust.runtime_collector_bindings b
          join qr_trust.destination_policies dp
            using (root_program_id, delegated_authority_id, issuer_id, destination_policy_id)
          join qr_trust.issuers i using (root_program_id, delegated_authority_id, issuer_id)
          join qr_trust.delegated_authorities a using (root_program_id, delegated_authority_id)
          join qr_trust.root_programs r using (root_program_id)
          join qr_trust.runtime_safety_providers p on p.provider_id = b.provider_id
          cross join lateral jsonb_array_elements(dp.approved_destinations) as d(value)
          where b.collector_role_oid = (select oid from pg_roles where rolname = session_user)
            and b.root_program_id = $1 and b.delegated_authority_id = $2 and b.issuer_id = $3
            and b.destination_policy_id = $4 and b.provider_id = $5 and b.destination_id = $6
            and dp.runtime_safety_policy->>'provider' = b.provider_id
            and d.value->>'destination_id' = b.destination_id
            and d.value->>'expected_final_url' = b.policy_url
            and p.base_url = b.provider_endpoint
            and dp.status = 'active' and i.enrollment_status = 'active'
            and a.status = 'active' and r.status = 'active' and p.status = 'active'
          limit 2
          for share of b, dp, i, a, r, p
        $function$
    """)
    op.execute("""
        revoke all on function qr_trust.runtime_collector_target(text,text,text,text,text,text)
        from public
    """)
    op.execute(r"""
        create function qr_trust.publish_runtime_collector_observation(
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
             or response_status not in ('usable', 'timeout', 'auth_failed', 'malformed', 'unavailable')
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
    """)
    op.execute("""
        revoke all on function qr_trust.publish_runtime_collector_observation(
          text,text,text,text,text,text,text,text
        ) from public
    """)


def downgrade() -> None:
    op.execute("lock table qr_trust.runtime_collector_bindings in access exclusive mode")
    op.execute("""
        do $$
        begin
          if exists (select 1 from qr_trust.runtime_collector_bindings) then
            raise exception 'Remove runtime collector assignments before downgrade';
          end if;
        end $$
    """)
    op.execute("""
        drop function qr_trust.publish_runtime_collector_observation(
          text,text,text,text,text,text,text,text
        )
    """)
    op.execute("drop function qr_trust.runtime_collector_target(text,text,text,text,text,text)")
    op.execute("drop table qr_trust.runtime_collector_bindings")
