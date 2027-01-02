-- The worker does not know which owners have work, and row-level security shows it nobody's tasks.
-- This returns only the next owner after the given one, going round, so a busy owner cannot block the rest.
create function next_derive_owner(after_owner uuid) returns table(user_id uuid, erase_epoch int)
 language sql stable security definer set search_path=public,pg_temp as
$$ with next_owner as (
  (select t.user_id from derive_tasks t where t.user_id>after_owner order by t.user_id limit 1)
  union all
  (select t.user_id from derive_tasks t order by t.user_id limit 1)
  limit 1)
 select n.user_id, o.erase_epoch from next_owner n join owner_state o on o.user_id=n.user_id $$;
revoke all on function next_derive_owner(uuid) from public;
grant execute on function next_derive_owner(uuid) to app;
