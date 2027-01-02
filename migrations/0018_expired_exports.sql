-- For the worker, which is not signed in as anybody. Random order, so one that keeps failing cannot block the others.
create function next_expired_export(finished_before timestamptz) returns table(user_id uuid, export_id uuid, erase_epoch int)
 language sql volatile security definer set search_path=public,pg_temp as
$$ select j.user_id, j.id, o.erase_epoch from export_jobs j join owner_state o on o.user_id=j.user_id
 where j.status='READY' and j.finished_at<=finished_before order by random() limit 1 $$;
revoke all on function next_expired_export(timestamptz) from public;
grant execute on function next_expired_export(timestamptz) to app;
