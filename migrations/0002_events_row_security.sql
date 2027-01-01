-- Fix for loophole 1: 0001 left events without row-level security.
alter table events enable row level security;
-- "force" applies the policy to the table owner too, not only to other roles.
alter table events force row level security;
create policy owner_only on events using (user_id = nullif(current_setting('app.user_id',true),'')::uuid) with check (user_id = nullif(current_setting('app.user_id',true),'')::uuid);
