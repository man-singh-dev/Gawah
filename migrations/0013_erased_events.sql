-- A hash of each erased event's ID, so a device that sends it again cannot bring it back.
create table erased_event_keys(user_id uuid not null, device_id uuid not null, key_hash bytea not null,
 primary key(user_id,device_id,key_hash), foreign key(user_id,device_id) references devices(user_id,id) on delete cascade);
alter table erased_event_keys enable row level security;
alter table erased_event_keys force row level security;
create policy owner_only on erased_event_keys using (user_id = nullif(current_setting('app.user_id',true),'')::uuid) with check (user_id = nullif(current_setting('app.user_id',true),'')::uuid);
grant select,insert,delete on erased_event_keys to app;
