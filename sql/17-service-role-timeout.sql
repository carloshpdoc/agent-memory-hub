-- agent-memory-hub — time limit for the hub's own writes
--
-- PostgREST connects as authenticator, whose statement_timeout is 8 s, and service_role inherits
-- it unless it sets its own. Every capture rewrites the whole conversation, and Postgres rebuilds
-- its full-text column: on multi-megabyte sessions that got close to 8 s and sometimes past it
-- (error 57014). anon and authenticated keep their limits.
-- Undo: alter role service_role reset statement_timeout; notify pgrst, 'reload config';

alter role service_role set statement_timeout = '20s';
notify pgrst, 'reload config';
