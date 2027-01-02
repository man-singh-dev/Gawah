-- Fix for loophole 3: one index entry holds at most about 2,700 bytes, but a sentence can be longer.
-- A SHA-256 hash is always 32 bytes.
drop index event_phrases_by_text;
alter table event_phrases add column normalised_hash bytea;
update event_phrases set normalised_hash = sha256(convert_to(normalised,'UTF8'));
alter table event_phrases alter column normalised_hash set not null;
create index event_phrases_by_hash on event_phrases(user_id,normalised_hash);
