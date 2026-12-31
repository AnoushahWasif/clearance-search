-- The app has no rights on these three tables. It can only call the functions below, which run as clearance_owner.
create table sign_ins (
    user_id uuid primary key references users on delete cascade,
    password_hash text not null
);

-- Only a hash of the token, so a copy of this table can't be used to sign in.
create table sessions (
    token_hash bytea primary key check (length(token_hash) = 32),
    user_id uuid not null references users on delete cascade,
    expires_at timestamptz not null
);
create index on sessions (user_id);

create table use_counts (
    key text primary key check (length(key) <= 200),
    started_at timestamptz not null,
    uses integer not null
);
create index on use_counts (started_at);

alter table sign_ins enable row level security;
alter table sessions enable row level security;
alter table use_counts enable row level security;
alter table sign_ins force row level security;
alter table sessions force row level security;
alter table use_counts force row level security;

create policy functions_only on sign_ins to clearance_owner using (true) with check (true);
create policy functions_only on sessions to clearance_owner using (true) with check (true);
create policy functions_only on use_counts to clearance_owner using (true) with check (true);
-- At sign-in nobody is set yet, so the usual rule on users would hide the account being looked up.
create policy sign_in_lookup on users for select to clearance_owner using (true);

create function find_sign_in(asked_email text) returns table (user_id uuid, password_hash text)
language sql stable security definer set search_path = pg_catalog, public, pg_temp
begin atomic
    select s.user_id, s.password_hash from users u join sign_ins s on s.user_id = u.id where u.email = asked_email;
end;

-- Checks the hash again and locks it: the password may have been changed, or the sign-in removed, while the app was
-- checking the old one.
create function start_session(for_user uuid, checked_hash text, new_token_hash bytea, lasts interval) returns boolean
language sql volatile security definer set search_path = pg_catalog, public, pg_temp
begin atomic
    delete from sessions s where s.user_id = for_user and s.expires_at <= now();
    with still_valid as (
        select s.user_id from sign_ins s where s.user_id = for_user and s.password_hash = checked_hash for share
    )
    insert into sessions (token_hash, user_id, expires_at)
    select new_token_hash, v.user_id, now() + lasts from still_valid v
    returning true;
end;

create function find_session(asked_token_hash bytea) returns uuid
language sql stable security definer set search_path = pg_catalog, public, pg_temp
begin atomic
    select s.user_id from sessions s where s.token_hash = asked_token_hash and s.expires_at > now();
end;

create function end_session(asked_token_hash bytea) returns void
language sql volatile security definer set search_path = pg_catalog, public, pg_temp
begin atomic
    delete from sessions s where s.token_hash = asked_token_hash;
end;

-- Signs the person out everywhere. An admin can also give a sign-in to someone who has none; nobody can do that for
-- themselves, or a person whose sign-in was just removed could put it back.
create function set_password(for_user uuid, new_hash text) returns void
language plpgsql volatile security definer set search_path = pg_catalog, public, pg_temp
as $$
begin
    if public.is_admin() then
        insert into public.sign_ins as s (user_id, password_hash) values (for_user, new_hash)
        on conflict (user_id) do update set password_hash = excluded.password_hash;
    else
        update public.sign_ins s set password_hash = new_hash
        where s.user_id = for_user and s.user_id = public.current_user_id();
        if not found then
            raise insufficient_privilege using message = 'not allowed to set this password';
        end if;
    end if;
    delete from public.sessions s where s.user_id = for_user;
end;
$$;

create function remove_sign_in(for_user uuid) returns boolean
language plpgsql volatile security definer set search_path = pg_catalog, public, pg_temp
as $$
declare
    existed boolean;
begin
    if not public.is_admin() then
        raise insufficient_privilege using message = 'only an admin can remove a sign-in';
    end if;
    delete from public.sign_ins s where s.user_id = for_user;
    existed := found;
    delete from public.sessions s where s.user_id = for_user;
    return existed;
end;
$$;

-- Counts one use and returns how many there have been since the window started. One statement, so two requests at the
-- same moment can't both see the last free place.
create function count_use(of_key text, window_length interval) returns integer
language sql volatile security definer set search_path = pg_catalog, public, pg_temp
begin atomic
    delete from use_counts u where u.key in (
        select old.key from use_counts old
        where old.started_at < now() - interval '1 day' and old.key <> of_key
        limit 20 for update skip locked
    );
    insert into use_counts as u (key, started_at, uses) values (of_key, now(), 1)
    on conflict (key) do update set
        uses = case when u.started_at <= now() - window_length then 1 else u.uses + 1 end,
        started_at = case when u.started_at <= now() - window_length then now() else u.started_at end
    returning uses;
end;

revoke execute on function
    find_sign_in(text), start_session(uuid, text, bytea, interval), find_session(bytea), end_session(bytea),
    set_password(uuid, text), remove_sign_in(uuid), count_use(text, interval)
from public;
grant execute on function
    find_sign_in(text), start_session(uuid, text, bytea, interval), find_session(bytea), end_session(bytea),
    set_password(uuid, text), remove_sign_in(uuid), count_use(text, interval)
to clearance_app;
