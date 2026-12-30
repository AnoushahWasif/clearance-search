-- Where a chunk came from, so an answer can point at it.
alter table chunks
    add column page integer check (page >= 1),
    add column heading text check (length(heading) between 1 and 500);

-- Headings often hold the word people search for, so they count too.
alter table chunks drop column words;
alter table chunks add column words tsvector not null
    generated always as (to_tsvector('english', coalesce(heading, '') || ' ' || body)) stored;
