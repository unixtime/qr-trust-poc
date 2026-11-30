\set ON_ERROR_STOP on

begin;

lock table qr_trust.runtime_collector_bindings in access exclusive mode;

create temporary table qrtrust_restore_collector_roles (
  source_role_oid oid primary key,
  role_name text not null unique,
  target_role_oid oid unique
) on commit drop;

insert into pg_temp.qrtrust_restore_collector_roles (source_role_oid, role_name)
select source_role_oid, role_name
from jsonb_to_recordset(:'collector_role_map_json'::jsonb)
  as captured(source_role_oid oid, role_name text);

update pg_temp.qrtrust_restore_collector_roles captured
set target_role_oid = target.oid
from pg_catalog.pg_roles target
where target.rolname::text = captured.role_name and target.rolcanlogin;

do $$
begin
  if exists (
    select 1
    from (
      select distinct collector_role_oid from qr_trust.runtime_collector_bindings
    ) restored
    full join pg_temp.qrtrust_restore_collector_roles captured
      on restored.collector_role_oid = captured.source_role_oid
    where restored.collector_role_oid is null or captured.source_role_oid is null
  ) then
    raise exception 'Captured role map must cover exactly the restored collector role OIDs';
  end if;

  if exists (
    select 1 from pg_temp.qrtrust_restore_collector_roles
    where target_role_oid is null
  ) then
    raise exception 'A captured collector role is missing or cannot log in on the restore target';
  end if;
end
$$;

create temporary table qrtrust_rebound_collector_bindings on commit drop as
select * from qr_trust.runtime_collector_bindings;

update pg_temp.qrtrust_rebound_collector_bindings binding
set collector_role_oid = captured.target_role_oid
from pg_temp.qrtrust_restore_collector_roles captured
where binding.collector_role_oid = captured.source_role_oid;

-- Replace the assignments together, including roles whose OIDs overlap after restore.
delete from qr_trust.runtime_collector_bindings;

insert into qr_trust.runtime_collector_bindings
select * from pg_temp.qrtrust_rebound_collector_bindings;

commit;
