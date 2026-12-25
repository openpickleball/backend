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
-- It refuses to run as anyone but the database's owner. It refuses an app
-- user that is missing, a superuser, bypasses row security, or has
-- CREATEROLE. It also refuses one that is a member, directly or through
-- another role, of a role with any of those, of the owner, of a role that
-- owns a table or function in public, or of pg_write_all_data,
-- pg_execute_server_program, pg_write_server_files, or
-- pg_read_server_files. Each run starts from
-- nothing, default privileges included, so a wider grant does not survive.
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
    strong text;
BEGIN
    -- Run only as the database's owner (the migration user). Another role,
    -- such as doadmin, would only get warnings and would set default
    -- privileges for itself, not for the role that runs migrate.
    IF NOT EXISTS (
        SELECT 1 FROM pg_database
        WHERE datname = current_database() AND datdba = current_user::regrole
    ) THEN
        RAISE EXCEPTION 'run this as the owner of database %: % does not own it',
            current_database(), current_user;
    END IF;

    -- Stop on a missing role, or one that could get past the grants: a
    -- superuser, a role that bypasses row security or creates roles, a
    -- member of the owner, of a role that owns something in public (an
    -- owner skips grants and can disable triggers), or of
    -- pg_write_all_data.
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
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = app_user AND rolcreaterole) THEN
        RAISE EXCEPTION 'role % has CREATEROLE: remove it with ALTER ROLE % NOCREATEROLE',
            app_user, app_user;
    END IF;
    -- The same attributes reached through membership: a member can SET
    -- ROLE to the stronger role.
    SELECT r.rolname INTO strong FROM pg_roles r
    WHERE r.oid <> app_role
        AND pg_has_role(app_role, r.oid, 'MEMBER')
        AND (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole)
    ORDER BY r.rolname
    LIMIT 1;
    IF strong IS NOT NULL THEN
        RAISE EXCEPTION 'role % is a member of %, directly or through another role, which is a superuser, bypasses row security, or has CREATEROLE: revoke the grant that leads to it',
            app_user, strong;
    END IF;
    -- The server roles read and write the server's files and run programs
    -- on it. A role missing from this Postgres version is skipped.
    SELECT r INTO strong
    FROM unnest(ARRAY[
        'pg_execute_server_program', 'pg_write_server_files', 'pg_read_server_files'
    ]) AS r
    WHERE to_regrole(r) IS NOT NULL AND pg_has_role(app_role, to_regrole(r), 'MEMBER')
    ORDER BY r
    LIMIT 1;
    IF strong IS NOT NULL THEN
        RAISE EXCEPTION 'role % is a member of %, directly or through another role: revoke the grant that leads to it',
            app_user, strong;
    END IF;
    IF pg_has_role(app_role, current_user::regrole, 'MEMBER') THEN
        RAISE EXCEPTION 'role % is a member of the owner %: revoke that membership',
            app_user, current_user;
    END IF;
    IF to_regrole('pg_write_all_data') IS NOT NULL
        AND pg_has_role(app_role, to_regrole('pg_write_all_data'), 'MEMBER') THEN
        RAISE EXCEPTION 'role % is a member of pg_write_all_data: revoke that membership',
            app_user;
    END IF;
    SELECT owned_name INTO owned FROM (
        SELECT c.relname::text AS owned_name, c.relowner AS owner
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
        UNION ALL
        SELECT p.proname::text, p.proowner
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public'
    ) objects
    WHERE pg_has_role(app_role, objects.owner, 'MEMBER')
    LIMIT 1;
    IF owned IS NOT NULL THEN
        RAISE EXCEPTION 'role % owns % (or is a member of its owner): make the owner own it first',
            app_user, owned;
    END IF;

    EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), app_user);

    -- Start from nothing, so running this again removes any wider grant.
    EXECUTE format('REVOKE ALL ON SCHEMA public FROM %I', app_user);
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I', app_user);
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', app_user);
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public REVOKE ALL ON TABLES FROM %I',
        current_user, app_user
    );
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public REVOKE ALL ON SEQUENCES FROM %I',
        current_user, app_user
    );
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I REVOKE ALL ON TABLES FROM %I',
        current_user, app_user
    );
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I REVOKE ALL ON SEQUENCES FROM %I',
        current_user, app_user
    );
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
