-- What an upload writes besides the event itself.

-- A changed resend leaves only a hash and a time here, never the second text.
create table event_conflicts(user_id uuid not null, device_id uuid not null, event_id text not null, fingerprint bytea not null, seen_at timestamptz not null,
 primary key(user_id,device_id,event_id,fingerprint),
 foreign key(user_id,device_id,event_id) references events(user_id,device_id,event_id) on delete cascade);

-- Work for the memory worker. Saved with the event, so a crash cannot lose it.
create table derive_tasks(user_id uuid not null, event_pk bigint not null, primary key(user_id,event_pk),
 foreign key(user_id,event_pk) references events(user_id,id) on delete cascade);

do $$ declare t text; begin foreach t in array array['event_conflicts','derive_tasks'] loop
 execute format('alter table %I enable row level security',t); execute format('alter table %I force row level security',t);
 execute format($p$create policy owner_only on %I using (user_id = nullif(current_setting('app.user_id',true),'')::uuid) with check (user_id = nullif(current_setting('app.user_id',true),'')::uuid)$p$,t);
end loop; end $$;
grant select,insert,delete on event_conflicts,derive_tasks to app;
