-- Who asked what, when, and which files the search showed them. Not the answer: it repeats text from files, and the
-- admin reading this may not be allowed to read them.
create table questions (
    id uuid primary key default gen_random_uuid(),
    user_id uuid not null references users,
    asked_at timestamptz not null default now(),
    question text not null check (length(question) between 1 and 1000),
    -- Not a foreign key, so the entry stays as it was after a file is deleted.
    document_ids uuid[] not null
);
create index on questions (asked_at desc);

alter table questions enable row level security;
alter table questions force row level security;

create policy read_own_or_admin on questions for select
    using (user_id = (select current_user_id()) or (select is_admin()));
create policy add_own on questions for insert
    with check (user_id = (select current_user_id()) and asked_at = now());

-- No update or delete: nobody can tidy up their own history through the app.
grant select, insert on questions to clearance_app;
