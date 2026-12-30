-- Runs as clearance_owner. The app logs in as clearance_app, which owns nothing.

create table users (
    id uuid primary key default gen_random_uuid(),
    email text not null unique check (email = lower(email) and length(email) <= 320)
);

-- A separate table, not a flag on users: the rules on users ask "is this an admin?", and a rule that reads its own
-- table never finishes.
create table admins (
    user_id uuid primary key references users on delete cascade
);

create table groups (
    id uuid primary key default gen_random_uuid(),
    name text not null unique check (length(name) between 1 and 200)
);

create table user_groups (
    user_id uuid not null references users on delete cascade,
    group_id uuid not null references groups on delete cascade,
    primary key (user_id, group_id)
);

-- Random ids: counting ones would show how many files exist, hidden ones included.
create table documents (
    id uuid primary key default gen_random_uuid(),
    title text not null check (length(title) between 1 and 500),
    created_by uuid not null references users,
    created_at timestamptz not null default now()
);

create table document_groups (
    document_id uuid not null references documents on delete cascade,
    group_id uuid not null references groups on delete cascade,
    primary key (document_id, group_id)
);

create table chunks (
    document_id uuid not null references documents on delete cascade,
    ordinal integer not null check (ordinal >= 0),
    body text not null check (length(body) between 1 and 20000),
    embedding vector(384) not null,
    words tsvector not null generated always as (to_tsvector('english', body)) stored,
    primary key (document_id, ordinal)
);

-- Null when nobody is set, and null matches no row, so forgetting to set a user shows nothing.
create function current_user_id() returns uuid
language sql stable
return nullif(current_setting('app.user_id', true), '')::uuid;

-- `return` ties this to the real admins table now. An `as $$...$$` body would look the name up on every call, and a
-- temporary table called admins would win.
create function is_admin() returns boolean
language sql stable
return exists (select from admins where user_id = current_user_id());

alter table users enable row level security;
alter table admins enable row level security;
alter table groups enable row level security;
alter table user_groups enable row level security;
alter table documents enable row level security;
alter table document_groups enable row level security;
alter table chunks enable row level security;

-- Without force, the owner of a table skips its rules.
alter table users force row level security;
alter table admins force row level security;
alter table groups force row level security;
alter table user_groups force row level security;
alter table documents force row level security;
alter table document_groups force row level security;
alter table chunks force row level security;

-- `(select f())` is worked out once per query; a bare `f()` would run once per row.

create policy read_self on admins for select
    using (user_id = (select current_user_id()));

create policy read_self_or_admin on users for select
    using (id = (select current_user_id()) or (select is_admin()));
create policy admin_adds on users for insert
    with check ((select is_admin()));

create policy read_own_or_admin on user_groups for select
    using (user_id = (select current_user_id()) or (select is_admin()));
create policy admin_adds on user_groups for insert
    with check ((select is_admin()));
create policy admin_removes on user_groups for delete
    using ((select is_admin()));

create policy read_own_or_admin on groups for select
    using (
        (select is_admin())
        or id in (select group_id from user_groups where user_id = (select current_user_id()))
    );
create policy admin_adds on groups for insert
    with check ((select is_admin()));
create policy admin_removes on groups for delete
    using ((select is_admin()));

create policy read_own_or_admin on document_groups for select
    using (
        (select is_admin())
        or group_id in (select group_id from user_groups where user_id = (select current_user_id()))
    );
create policy admin_adds on document_groups for insert
    with check ((select is_admin()));
create policy admin_removes on document_groups for delete
    using ((select is_admin()));

create policy read_shared_or_admin on documents for select
    using (
        (select is_admin())
        or id in (
            select dg.document_id
            from document_groups dg
            join user_groups ug using (group_id)
            where ug.user_id = (select current_user_id())
        )
    );
create policy admin_adds on documents for insert
    with check ((select is_admin()) and created_by = (select current_user_id()));
create policy admin_removes on documents for delete
    using ((select is_admin()));

-- No admin exception here: an admin manages files by title and reads the text only through a group, like anyone else.
create policy read_shared on chunks for select
    using (
        document_id in (
            select dg.document_id
            from document_groups dg
            join user_groups ug using (group_id)
            where ug.user_id = (select current_user_id())
        )
    );
create policy admin_adds on chunks for insert
    with check ((select is_admin()));

grant select on users, admins, groups, user_groups, documents, document_groups, chunks to clearance_app;
grant insert on users, groups, user_groups, documents, document_groups, chunks to clearance_app;
-- Chunks have no delete: they go when their document goes. Nothing has update, so a file can't be swapped under the
-- same id. The first admin is made outside the app.
grant delete on groups, user_groups, documents, document_groups to clearance_app;
