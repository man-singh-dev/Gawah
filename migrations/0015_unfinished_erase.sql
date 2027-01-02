-- For the worker, which is not signed in as anybody. A request this old was probably cut off by a crash.
-- Random order, so one erase that keeps failing cannot block the others.
create function next_unfinished_erase(older_than timestamptz) returns table(user_id uuid, request_id uuid)
 language sql volatile security definer set search_path=public,pg_temp as
$$ select e.user_id, e.request_id from erase_requests e where e.finished_at is null and e.requested_at<older_than order by random() limit 1 $$;
revoke all on function next_unfinished_erase(timestamptz) from public;
grant execute on function next_unfinished_erase(timestamptz) to app;
create index unfinished_erases on erase_requests(requested_at) where finished_at is null;
