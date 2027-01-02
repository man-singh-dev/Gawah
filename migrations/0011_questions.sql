-- What we keep of a question. There is no column for the answer text on purpose:
-- it is written again from the citations each time, so an erased quote has nowhere to stay.
alter table answers
 add column question text not null,
 add column asked_at timestamptz not null,
 add column utc_offset_minutes smallint not null,
 add column status text not null check (status in ('ANSWERED','NO_SUPPORT','NEEDS_DETAIL')),
 add column more_found boolean not null,     -- more memories matched than we show
 add column still_building boolean not null; -- some events were not turned into memories yet
