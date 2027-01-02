-- A worker holds a job for 60 seconds at a time. If it dies, the next one takes over with a new token.
alter table export_jobs
 add column lease_token uuid,
 add column lease_until timestamptz,
 add column attempts int not null default 0,
 add column finished_at timestamptz;
-- FAILED: given up after several tries, so the owner can start again.
alter table export_jobs drop constraint export_jobs_status_check;
alter table export_jobs add constraint export_jobs_status_check check (status in ('QUEUED','RUNNING','READY','FAILED'));
drop index one_active_export;
create unique index one_active_export on export_jobs(user_id) where status in ('QUEUED','RUNNING');

-- The worker is not signed in as anybody. Uses the database clock, because workers may run on different computers.
create function claim_export(new_token uuid) returns table(user_id uuid, export_id uuid, cutoff bigint, requested_at timestamptz, attempts int, erase_epoch int)
 language sql volatile security definer set search_path=public,pg_temp as
$$ update export_jobs j set status='RUNNING', lease_token=new_token, lease_until=clock_timestamp()+interval '60 seconds', attempts=j.attempts+1
 from owner_state o
 where o.user_id=j.user_id and (j.user_id,j.id)=(
  select w.user_id, w.id from export_jobs w
  where w.status='QUEUED' or (w.status='RUNNING' and w.lease_until<clock_timestamp())
  order by w.requested_at limit 1 for update skip locked)
 returning j.user_id, j.id, j.cutoff, j.requested_at, j.attempts, o.erase_epoch $$;
revoke all on function claim_export(uuid) from public;
grant execute on function claim_export(uuid) to app;
