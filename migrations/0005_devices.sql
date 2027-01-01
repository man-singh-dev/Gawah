-- Devices: secret version, switch version and the history of the switch.
alter table devices
 add column secret_version int not null default 1,
 add column switch_version int not null default 0,
 add column registered_at timestamptz not null,
 add unique (id); -- a signed request names only its device

-- Registration writes version 0 as "off", so the first off period starts there.
create table switch_reports(user_id uuid not null, device_id uuid not null, version int not null, switch_on boolean not null, reported_at timestamptz not null, record_no bigint not null default nextval('record_no'),
 primary key(user_id,device_id,version), foreign key(user_id,device_id) references devices(user_id,id) on delete cascade);
alter table switch_reports enable row level security;
alter table switch_reports force row level security;
create policy owner_only on switch_reports using (user_id = nullif(current_setting('app.user_id',true),'')::uuid) with check (user_id = nullif(current_setting('app.user_id',true),'')::uuid);
grant select,insert on switch_reports to app; -- history is never rewritten

-- Runs before we know the owner, like find_session.
create function find_device(wanted_device uuid) returns table(user_id uuid, secret_version int, erase_epoch int)
 language sql stable security definer set search_path=public,pg_temp as
$$ select d.user_id, d.secret_version, o.erase_epoch from devices d join owner_state o on o.user_id=d.user_id where d.id=wanted_device $$;
revoke all on function find_device(uuid) from public;
grant execute on function find_device(uuid) to app;
