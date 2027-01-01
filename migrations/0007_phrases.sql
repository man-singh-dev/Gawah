-- The cleaned sentences of each event, so we can find where else the same one was said.
create table event_phrases(user_id uuid not null, event_pk bigint not null, place int not null, normalised text not null,
 primary key(user_id,event_pk,place), foreign key(user_id,event_pk) references events(user_id,id) on delete cascade);
-- This is the version that breaks, for loophole 3: an index on the text itself.
create index event_phrases_by_text on event_phrases(user_id,normalised);
alter table event_phrases enable row level security;
alter table event_phrases force row level security;
create policy owner_only on event_phrases using (user_id = nullif(current_setting('app.user_id',true),'')::uuid) with check (user_id = nullif(current_setting('app.user_id',true),'')::uuid);
grant select,insert,delete on event_phrases to app;
