-- Read-only access for the off-platform backup user (issue #67, ADR 0089).
--
-- The off-platform backup job runs in a separate DigitalOcean account
-- and connects to production as the backup user (open_backup) to run
-- pg_dump. The owner (open, the migration user) owns every table. This
-- file gives the backup user only what pg_dump reads:
--
-- * CONNECT on the database and USAGE on schema public, but not CREATE.
-- * SELECT on every table and every sequence. Never INSERT, UPDATE,
--   DELETE, TRUNCATE, REFERENCES, or TRIGGER, and never USAGE on a
--   sequence: USAGE allows nextval, which writes.
-- * The same SELECT for tables and sequences the owner creates later (a
--   later migration), through default privileges, so a backup never
--   misses a new table.
--
-- It refuses to run as anyone but the database's owner. It refuses a
-- backup user that is missing, is the owner, a superuser, bypasses row
-- security, or has CREATEROLE, REPLICATION, or CREATEDB. It also
-- refuses one that is a member, directly or through another role, of a
-- role that is a superuser, bypasses row security, or has CREATEROLE or
-- REPLICATION, of the owner, of a role that owns a table or function in
-- public, or of pg_write_all_data or the server file and program roles.
-- It refuses one that is a member of any other role at all, except the
-- read roles pg_read_all_data, pg_read_all_stats, pg_stat_scan_tables,
-- and pg_monitor (with pg_read_all_settings, which pg_monitor holds):
-- a role such as open_app would lend it its writes, and one such as
-- pg_signal_backend or pg_maintain would let it end sessions or lock
-- tables. It refuses to run while PUBLIC holds CREATE on the database, a
-- privilege other than SELECT on a table or a column, or USAGE or UPDATE
-- on a sequence, in public. Each run starts from nothing, default privileges
-- included, so a wider grant does not survive. PUBLIC's default
-- TEMPORARY on the database remains: a temporary table lasts one
-- session and no one else sees it.
--
-- Run it as the owner, against the app's database, once open_backup
-- exists, and again after any change to the backup user. Running it again
-- is safe:
--
--   psql "<the database's own connection string, as open>" -v ON_ERROR_STOP=1 -f docs/runbooks/backup-user-grants.sql
--
-- docs/runbooks/data-store-access.md says when and how. To use another
-- role name, change the one line that sets backup_user. There are no psql
-- meta-commands, so apps/database/tests/test_backup_user_grants.py runs
-- this exact file in the tests.

DO $grants$
DECLARE
    backup_user text := 'open_backup';
    backup_role regrole;
    owned text;
    strong text;
BEGIN
    -- Run only as the database's owner (the migration user). Another role,
    -- such as doadmin, would set default privileges for itself, not for
    -- the role that runs migrate.
    IF NOT EXISTS (
        SELECT 1 FROM pg_database
        WHERE datname = current_database() AND datdba = current_user::regrole
    ) THEN
        RAISE EXCEPTION 'run this as the owner of database %: % does not own it',
            current_database(), current_user;
    END IF;

    SELECT oid::regrole INTO backup_role FROM pg_roles WHERE rolname = backup_user;
    IF backup_role IS NULL THEN
        RAISE EXCEPTION 'role % does not exist: create it first', backup_user;
    END IF;
    IF backup_user = current_user THEN
        RAISE EXCEPTION 'run this as the owner, not as %', backup_user;
    END IF;
    IF EXISTS (
        SELECT 1 FROM pg_roles
        WHERE rolname = backup_user AND (rolsuper OR rolbypassrls)
    ) THEN
        RAISE EXCEPTION 'role % is a superuser or bypasses row security', backup_user;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = backup_user AND rolcreaterole) THEN
        RAISE EXCEPTION 'role % has CREATEROLE: remove it with ALTER ROLE % NOCREATEROLE',
            backup_user, backup_user;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = backup_user AND rolreplication) THEN
        RAISE EXCEPTION 'role % has REPLICATION: remove it with ALTER ROLE % NOREPLICATION',
            backup_user, backup_user;
    END IF;
    IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = backup_user AND rolcreatedb) THEN
        RAISE EXCEPTION 'role % has CREATEDB: remove it with ALTER ROLE % NOCREATEDB',
            backup_user, backup_user;
    END IF;
    -- The same attributes reached through membership: a member can SET
    -- ROLE to the stronger role.
    SELECT r.rolname INTO strong FROM pg_roles r
    WHERE r.oid <> backup_role
        AND pg_has_role(backup_role, r.oid, 'MEMBER')
        AND (r.rolsuper OR r.rolbypassrls OR r.rolcreaterole OR r.rolreplication)
    ORDER BY r.rolname
    LIMIT 1;
    IF strong IS NOT NULL THEN
        RAISE EXCEPTION 'role % is a member of %, directly or through another role, which is a superuser, bypasses row security, or has CREATEROLE or REPLICATION: revoke the grant that leads to it',
            backup_user, strong;
    END IF;
    -- The server roles read and write the server's files and run programs
    -- on it. A role missing from this Postgres version is skipped.
    SELECT r INTO strong
    FROM unnest(ARRAY[
        'pg_execute_server_program', 'pg_write_server_files', 'pg_read_server_files'
    ]) AS r
    WHERE to_regrole(r) IS NOT NULL AND pg_has_role(backup_role, to_regrole(r), 'MEMBER')
    ORDER BY r
    LIMIT 1;
    IF strong IS NOT NULL THEN
        RAISE EXCEPTION 'role % is a member of %, directly or through another role: revoke the grant that leads to it',
            backup_user, strong;
    END IF;
    IF pg_has_role(backup_role, current_user::regrole, 'MEMBER') THEN
        RAISE EXCEPTION 'role % is a member of the owner %: revoke that membership',
            backup_user, current_user;
    END IF;
    IF to_regrole('pg_write_all_data') IS NOT NULL
        AND pg_has_role(backup_role, to_regrole('pg_write_all_data'), 'MEMBER') THEN
        RAISE EXCEPTION 'role % is a member of pg_write_all_data, directly or through another role: revoke the grant that leads to it',
            backup_user;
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
    WHERE pg_has_role(backup_role, objects.owner, 'MEMBER')
    LIMIT 1;
    IF owned IS NOT NULL THEN
        RAISE EXCEPTION 'role % owns % (or is a member of its owner): make the owner own it first',
            backup_user, owned;
    END IF;
    -- Any other membership: a role such as open_app would lend the backup
    -- role its writes, and predefined roles such as pg_signal_backend or
    -- pg_maintain end sessions or lock tables. Only these read roles may
    -- stay; pg_monitor brings in pg_read_all_settings too.
    SELECT r.rolname INTO strong FROM pg_roles r
    WHERE r.oid <> backup_role
        AND pg_has_role(backup_role, r.oid, 'MEMBER')
        AND r.rolname NOT IN (
            'pg_read_all_data', 'pg_read_all_stats', 'pg_stat_scan_tables',
            'pg_monitor', 'pg_read_all_settings'
        )
    ORDER BY r.rolname
    LIMIT 1;
    IF strong IS NOT NULL THEN
        RAISE EXCEPTION 'role % is a member of %, directly or through another role: a backup role belongs to no role but pg_read_all_data, pg_read_all_stats, pg_stat_scan_tables, pg_monitor, and pg_read_all_settings (which pg_monitor holds); revoke the grant that leads to it',
            backup_user, strong;
    END IF;
    -- PUBLIC's CREATE on the database would let the backup role create
    -- schemas. Its TEMPORARY stays: temporary tables last one session and
    -- no one else sees them.
    IF EXISTS (
        SELECT 1 FROM pg_database d
        CROSS JOIN LATERAL aclexplode(d.datacl) acl
        WHERE d.datname = current_database()
            AND acl.grantee = 0
            AND acl.privilege_type = 'CREATE'
    ) THEN
        RAISE EXCEPTION 'PUBLIC holds CREATE on database %: revoke it with REVOKE CREATE ON DATABASE % FROM PUBLIC',
            quote_ident(current_database()), quote_ident(current_database());
    END IF;
    -- Every role holds what PUBLIC holds. PUBLIC must not write a table or
    -- move a sequence in public.
    SELECT c.relname INTO owned
    FROM pg_class c
    JOIN pg_namespace n ON n.oid = c.relnamespace
    CROSS JOIN LATERAL aclexplode(c.relacl) acl
    WHERE n.nspname = 'public'
        AND acl.grantee = 0
        AND (
            (c.relkind IN ('r', 'p', 'v', 'm', 'f') AND acl.privilege_type <> 'SELECT')
            OR (c.relkind = 'S' AND acl.privilege_type IN ('USAGE', 'UPDATE'))
        )
    ORDER BY c.relname
    LIMIT 1;
    IF owned IS NOT NULL THEN
        RAISE EXCEPTION 'PUBLIC holds a privilege other than SELECT on %: revoke it from PUBLIC first',
            owned;
    END IF;
    -- The same for a column grant, such as UPDATE (name) TO PUBLIC.
    SELECT format('%s.%s', c.relname, a.attname) INTO owned
    FROM pg_attribute a
    JOIN pg_class c ON c.oid = a.attrelid
    JOIN pg_namespace n ON n.oid = c.relnamespace
    CROSS JOIN LATERAL aclexplode(a.attacl) acl
    WHERE n.nspname = 'public'
        AND acl.grantee = 0
        AND acl.privilege_type <> 'SELECT'
    ORDER BY 1
    LIMIT 1;
    IF owned IS NOT NULL THEN
        RAISE EXCEPTION 'PUBLIC holds a column privilege other than SELECT on %: revoke it from PUBLIC first',
            owned;
    END IF;

    -- Start from nothing, so running this again removes any wider grant,
    -- on the database itself too (CREATE, TEMPORARY granted to the role).
    -- TEMPORARY that PUBLIC holds by default remains, which is harmless.
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM %I', current_database(), backup_user);
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO %I', current_database(), backup_user);
    EXECUTE format('REVOKE ALL ON SCHEMA public FROM %I', backup_user);
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA public FROM %I', backup_user);
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM %I', backup_user);
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public REVOKE ALL ON TABLES FROM %I',
        current_user, backup_user
    );
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public REVOKE ALL ON SEQUENCES FROM %I',
        current_user, backup_user
    );
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I REVOKE ALL ON TABLES FROM %I',
        current_user, backup_user
    );
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I REVOKE ALL ON SEQUENCES FROM %I',
        current_user, backup_user
    );
    -- Postgres 15 and later already keep CREATE on public from PUBLIC.
    REVOKE CREATE ON SCHEMA public FROM PUBLIC;

    EXECUTE format('GRANT USAGE ON SCHEMA public TO %I', backup_user);
    EXECUTE format('GRANT SELECT ON ALL TABLES IN SCHEMA public TO %I', backup_user);
    -- SELECT only: pg_dump reads a sequence's position with SELECT, and
    -- USAGE would allow nextval.
    EXECUTE format('GRANT SELECT ON ALL SEQUENCES IN SCHEMA public TO %I', backup_user);

    -- Tables and sequences this owner creates later.
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT ON TABLES TO %I',
        current_user, backup_user
    );
    EXECUTE format(
        'ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT ON SEQUENCES TO %I',
        current_user, backup_user
    );
END
$grants$;
