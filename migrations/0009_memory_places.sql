-- Which sentence of the event is the witness, counted from 0. An event can hold several.
alter table memory_sources add column place int not null;
