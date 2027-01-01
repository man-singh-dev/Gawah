-- Login and token lookup. Both run before we know who the owner is, so row-level security cannot help.
-- They run as the table owner and return only what the app needs for one email or one token.
create function find_login(wanted_email text) returns table(user_id uuid, password_hash text, erase_epoch int)
 language sql stable security definer set search_path=public,pg_temp as
$$ select u.id, u.password_hash, o.erase_epoch from users u join owner_state o on o.user_id=u.id where u.email=wanted_email $$;
create function find_session(wanted_hash bytea, right_now timestamptz) returns table(user_id uuid, erase_epoch int)
 language sql stable security definer set search_path=public,pg_temp as
$$ select s.user_id, o.erase_epoch from sessions s join owner_state o on o.user_id=s.user_id where s.token_hash=wanted_hash and s.expires_at>right_now $$;
revoke all on function find_login(text), find_session(bytea,timestamptz) from public;
grant execute on function find_login(text), find_session(bytea,timestamptz) to app;
