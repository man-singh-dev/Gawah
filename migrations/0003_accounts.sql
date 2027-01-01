-- Accounts and sessions. The login and token lookup functions come with the login endpoint.
alter table users
 add column email text not null unique, -- already normalised by the app
 add column password_hash text not null,
 add column created_at timestamptz not null default now();
-- Only the columns sign-up fills in. The app still cannot read, change or delete a user.
grant insert (id, email, password_hash) on users to app;

create table sessions(user_id uuid not null references users, token_hash bytea not null unique, expires_at timestamptz not null, primary key(user_id,token_hash));
alter table sessions enable row level security;
alter table sessions force row level security;
create policy owner_only on sessions using (user_id = nullif(current_setting('app.user_id',true),'')::uuid) with check (user_id = nullif(current_setting('app.user_id',true),'')::uuid);
grant select,insert,delete on sessions to app;
