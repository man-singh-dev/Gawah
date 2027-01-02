-- The timeline and the search for answers both read an owner's events by time.
create index events_by_time on events(user_id,captured_at);
