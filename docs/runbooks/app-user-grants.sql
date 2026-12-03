-- Least privilege for the runtime database user (issue #103, ADR 0087).
--
-- The app's requests and tasks connect as the app user (open_app, the
-- connection pool's user). The owner (open, the migration user that
-- DIRECT_DATABASE_URL names) owns every table. This file gives the app
-- user only what it needs:
--
-- * CONNECT on the database and USAGE on schema public, but not CREATE.
-- * SELECT, INSERT, UPDATE, and DELETE on every table, and USAGE and
--   SELECT on every sequence. Never TRUNCATE, REFERENCES, or TRIGGER.
-- * The same for tables and sequences the owner creates later (a later
--   migration), through default privileges.
-- * Only SELECT and INSERT on audit_auditevent: the audit log is
--   append-only, and the app user is not its owner, so it cannot disable
--   the append-only trigger either.
--
-- Run it as the owner, against the app's database, in two steps:
--
-- 1. Before the first deploy, once open_app exists and open owns the
--    database. No table exists yet, so this sets the default privileges
--    that grant the tables the first migrate creates, and skips the audit
--    table with a notice.
-- 2. After the first migrate, again, to apply the audit table's rules.
--    Until then open_app holds UPDATE and DELETE on audit_auditevent
--    through the default privileges; the append-only trigger and the ORM
--    still refuse those changes.
--
-- Run it again after a migration adds a table that needs narrower grants
-- than the defaults. Running it again is safe:
--
--   psql "$DIRECT_DATABASE_URL" -v ON_ERROR_STOP=1 -f docs/runbooks/app-user-grants.sql
--
-- docs/runbooks/data-store-access.md says when and how. To use another
-- role name, change the one line that sets app_user. There are no psql
-- meta-commands, so apps/database/tests/test_app_user_grants.py runs this
-- exact file in the tests.

DO $grants$
DECLARE
    app_user text := 'open_app';
    app_role regrole;
    owned text;
BEGIN
    -- Stop on a missing role, a role that can bypass every check, or a
    -- role that owns something here (an owner skips grants and triggers).
    SELECT oid::regrole INTO app_role FROM pg_roles WHERE rolname = app_user;
    IF app_role IS NULL THEN
        RAISE EXCEPTION 'role % does not exist: create it first', app_user;
    END IF;
    IF app_user = current_user THEN
        RAISE EXCEPTION 'run this as the owner, not as %', app_user;
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = app_user AND (rolsuper OR rolbypassrls)
    ) THEN
        RAISE EXCEPTION 'role % is a superuser or bypasses row security', app_user;
    END IF;
    SELECT c.relname INTO owned
    FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
    WHERE n.nspname = 'public' AND c.relowner = app_role
    LIMIT 1;
    IF owned IS NOT NULL THEN
        RAISE EXCEPTION 'role % owns %: make the owner own it first', app_user, owned;
    END IF;

    EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), app_user);

    -- Start from nothing, so running this again removes any wider grant.
    EXECUTE format('REVOKE ALL ON SCHEMA public FROM %I', app_user);
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I', app_user);
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', app_user);
    -- Postgres 15 and later already keep CREATE on public from PUBLIC.
    REVOKE CREATE ON SCHEMA public FROM PUBLIC;

    EXECUTE format('GRANT USAGE ON SCHEMA public TO %I', app_user);
    EXECUTE format(
        'GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO %I',
        app_user
    );
    EXECUTE format(
        'GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO %I', app_user
    );

    -- Tables and sequences this owner creates later.
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
        'GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I',
        current_user, app_user
    );
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public '
        'GRANT USAGE, SELECT ON SEQUENCES TO %I',
        current_user, app_user
    );

    -- The audit log is append-only. Before the first migrate the table
    -- does not exist yet: run this file again after migrate.
    IF to_regclass('public.audit_auditevent') IS NOT NULL THEN
        EXECUTE format(
            'REVOKE UPDATE, DELETE, TRUNCATE ON TABLE public.audit_auditevent FROM %I',
            app_user
        );
    ELSE
        RAISE NOTICE 'audit_auditevent does not exist yet: run this file again after migrate';
    END IF;
END
$grants$;
