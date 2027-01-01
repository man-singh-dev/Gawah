-- Gawah: the constraints, policies and functions that carry the guarantees.
-- Starting point for the first SQL migration. Add the remaining columns and tables from DESIGN.md section 6.
-- The migrate container creates role "app" BEFORE this file runs, with the random password from the setup volume:
--   create role app login password '<random>' nosuperuser nobypassrls;
-- The setup container cannot do this. It runs before the database starts, because it also creates the database's own password.
-- Run this file as a role that can bypass row-level security (the Docker "postgres" user can).
-- The SECURITY DEFINER functions below need that to see every owner's rows.
-- Still to add: offset and local date on events; record_no on devices, switch_reports and answers; email and password_hash on users, with an insert grant on only those columns and id; sessions; login and token functions.

create table users(id uuid primary key);
create table owner_state(user_id uuid primary key references users, erase_epoch int not null default 0, erased_until timestamptz);
create table devices(user_id uuid not null references users, id uuid not null, switch_on boolean not null default false, revoked_at timestamptz, primary key(user_id,id));
create sequence record_no cache 1; -- export cutoff; keep cache at 1
create table events(user_id uuid not null, id bigint generated always as identity, public_id uuid not null default gen_random_uuid(), record_no bigint not null default nextval('record_no'), captured_at timestamptz not null, device_id uuid not null, event_id text not null, fingerprint bytea not null, payload text not null,
 primary key(user_id,id), unique(user_id,device_id,event_id), unique(user_id,public_id), foreign key(user_id,device_id) references devices(user_id,id) on delete cascade);
create table memories(user_id uuid not null, id uuid not null, kind text not null, primary key(user_id,id));
create table memory_sources(user_id uuid not null, memory_id uuid not null, event_pk bigint not null, primary key(user_id,memory_id,event_pk),
 foreign key(user_id,memory_id) references memories(user_id,id) on delete cascade,
 foreign key(user_id,event_pk) references events(user_id,id) on delete cascade);
create index on memory_sources(user_id,event_pk);
create table answers(user_id uuid not null, id uuid not null, primary key(user_id,id));
create table answer_citations(user_id uuid not null, answer_id uuid not null, memory_id uuid not null, event_pk bigint not null,
 primary key(user_id,answer_id,memory_id,event_pk),
 foreign key(user_id,answer_id) references answers(user_id,id) on delete cascade,
 foreign key(user_id,memory_id,event_pk) references memory_sources(user_id,memory_id,event_pk) on delete cascade);
create index on answer_citations(user_id,memory_id,event_pk);
create table entities(id uuid primary key default gen_random_uuid(), key_hmac bytea not null unique);
create table entity_links(user_id uuid not null, event_pk bigint not null, entity_id uuid not null references entities, label text not null,
 primary key(user_id,event_pk,entity_id), foreign key(user_id,event_pk) references events(user_id,id) on delete cascade);
create index on entity_links(entity_id);
create function require_source() returns trigger language plpgsql security definer set search_path=public,pg_temp as $$
declare u uuid; m uuid;
begin
 if tg_table_name='memories' then u:=new.user_id; m:=new.id; else u:=old.user_id; m:=old.memory_id; end if;
 if exists(select 1 from memories where user_id=u and id=m) and not exists(select 1 from memory_sources where user_id=u and memory_id=m) then
  raise exception 'memory has no source event' using errcode='23514'; end if;
 return null; end $$;
create constraint trigger memory_needs_source after insert on memories deferrable initially deferred for each row execute function require_source();
create constraint trigger memory_keeps_source after delete on memory_sources deferrable initially deferred for each row execute function require_source();
create function gc_entities(ids uuid[]) returns void language plpgsql security definer set search_path=public,pg_temp as $$
begin
 perform 1 from entities where id=any(ids) order by id for update;
 delete from entities e where e.id=any(ids) and not exists(select 1 from entity_links l where l.entity_id=e.id);
end $$;
do $$ declare t text; begin foreach t in array array['owner_state','devices','events','memories','memory_sources','answers','answer_citations','entity_links'] loop
 execute format('alter table %I enable row level security',t); execute format('alter table %I force row level security',t);
 execute format($p$create policy owner_only on %I using (user_id = nullif(current_setting('app.user_id',true),'')::uuid) with check (user_id = nullif(current_setting('app.user_id',true),'')::uuid)$p$,t);
end loop; end $$;
grant select,insert,update on owner_state to app; -- no delete: it holds the last erase time
grant select,insert,update,delete on devices,memories,answers to app;
-- No update here: evidence is added or erased, never rewritten or moved. The triggers above do not check updates.
grant select,insert,delete on events,memory_sources,answer_citations,entity_links to app;
grant select,insert on entities to app; grant update(key_hmac) on entities to app; -- users: sign-up may insert id, email and password_hash, nothing else. Login reads through a function
revoke all on function gc_entities(uuid[]) from public; grant execute on function gc_entities(uuid[]) to app;
grant usage on sequence record_no to app;
-- Counts are integers, so this table has no place for deleted text.
create table erase_audit(seq bigint primary key, user_id uuid not null, erased_at timestamptz not null,
 events bigint not null, memories bigint not null, devices bigint not null, answers bigint not null, links bigint not null,
 prev_mac bytea not null unique, mac bytea not null);
grant select,insert on erase_audit to app; -- no update, delete or truncate
alter table erase_audit enable row level security; alter table erase_audit force row level security;
create policy owner_reads on erase_audit for select using (user_id = nullif(current_setting('app.user_id',true),'')::uuid);
create policy owner_adds on erase_audit for insert with check (user_id = nullif(current_setting('app.user_id',true),'')::uuid);
-- The newest entry may belong to another owner, so the app gets only its number and hash. Never return either to a user.
create function audit_head(out last_seq bigint, out last_mac bytea) language sql stable security definer set search_path=public,pg_temp as
$$ select seq, mac from erase_audit order by seq desc limit 1 $$;
revoke all on function audit_head() from public; grant execute on function audit_head() to app;
-- The app holds the 'audit' advisory lock while it reads the head, computes mac and inserts.