-- Saved before anything is deleted, so a crash in the middle cannot lose the request.
create table erase_requests(user_id uuid not null references users, request_id uuid not null, requested_at timestamptz not null, finished_at timestamptz,
 audit_mac bytea, -- finds the receipt
 primary key(user_id,request_id));
alter table erase_requests enable row level security;
alter table erase_requests force row level security;
create policy owner_only on erase_requests using (user_id = nullif(current_setting('app.user_id',true),'')::uuid) with check (user_id = nullif(current_setting('app.user_id',true),'')::uuid);
grant select,insert,update on erase_requests to app; -- no delete: a retry must find it

-- Erasing everything asks for the password again. This returns only the signed-in owner's own hash.
create function own_password_hash() returns text
 language sql stable security definer set search_path=public,pg_temp as
$$ select password_hash from users where id = nullif(current_setting('app.user_id',true),'')::uuid $$;
revoke all on function own_password_hash() from public;
grant execute on function own_password_hash() to app;
