-- 0019_memory_trust: forgotten facts stay forgotten, and earlier "remember this" notes show up.
--
-- `memory_forgotten` holds a digest (never the text) of each fact the user deleted, so that it is
-- not learned again from a later conversation.
--
-- Rows of any type outside the profile types were listed nowhere, so nobody could check or delete
-- them. They become facts about the user that wait for confirmation on the dashboard.

CREATE TABLE memory_forgotten (
    digest       TEXT PRIMARY KEY,
    forgotten_at TEXT NOT NULL
);

UPDATE memory_items SET type = 'user', source = source || ':unconfirmed'
WHERE type NOT IN ('user', 'preference', 'relationship', 'event', 'task') AND vault_path IS NULL AND source NOT LIKE '%:unconfirmed';
