-- The same rule as before, written so PostgreSQL can look up a person's files in the primary key. With `in (...)` it
-- checked every chunk in the table. There is no vector or word index on purpose: see docs/ARCHITECTURE.md.
alter policy read_shared on chunks
    using (
        document_id = any (array(
            select dg.document_id
            from document_groups dg
            join user_groups ug using (group_id)
            where ug.user_id = (select current_user_id())
        ))
    );
