-- "cutoff" comes from the record_no sequence. Records numbered below it are in the export. Never show it to anyone.
create table export_jobs(user_id uuid not null references users, id uuid not null, cutoff bigint not null default nextval('record_no'), requested_at timestamptz not null,
 status text not null default 'QUEUED' check (status in ('QUEUED','RUNNING','READY')),
 primary key(user_id,id));
create unique index one_active_export on export_jobs(user_id) where status<>'READY';
-- The file is kept here and not on disk, so an erase removes it in the same transaction.
create table export_chunks(user_id uuid not null, export_id uuid not null, number int not null, content bytea not null check (octet_length(content)<=1048576),
 primary key(user_id,export_id,number), foreign key(user_id,export_id) references export_jobs(user_id,id) on delete cascade);
do $$ declare t text; begin foreach t in array array['export_jobs','export_chunks'] loop
 execute format('alter table %I enable row level security',t); execute format('alter table %I force row level security',t);
 execute format($p$create policy owner_only on %I using (user_id = nullif(current_setting('app.user_id',true),'')::uuid) with check (user_id = nullif(current_setting('app.user_id',true),'')::uuid)$p$,t);
end loop; end $$;
grant select,insert,update,delete on export_jobs to app;
grant select,insert,delete on export_chunks to app;
