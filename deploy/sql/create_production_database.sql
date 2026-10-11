-- Create the DailyDigest production database and its logins (docs/operations/vps_production.md).
--
-- NOT RUN BY ANY CODE OR TEST AGAINST THE REAL SERVER. A future operator runs it once, as a
-- PostgreSQL superuser, at the cutover step "Create the production database":
--
--     sudo -u postgres psql -X -v ON_ERROR_STOP=1 -f deploy/sql/create_production_database.sql
--
-- It creates NO password. The operator sets each login's password afterwards with
-- `\password <role>` (psql encrypts it client-side; nothing is typed into a file, a shell
-- history or this script), then puts it in the matching passfile (see the runbook).
--
-- What it makes (all names overridable with `-v name=value`; the defaults are the plan):
--
--   privilege_role (dailydigest_app)   NOLOGIN group role that migration 0001 grants the
--                                      runtime privileges to. Created only if it is missing;
--                                      an existing one (the development login of the same
--                                      name) is left exactly as it is.
--   migrate_role   (dailydigest_prod_migrate)   LOGIN. OWNS the database, so it owns the schema
--                                      the migrations create. The only login that runs DDL.
--   runtime_role   (dailydigest_prod_app)       LOGIN, a MEMBER of privilege_role: the runtime
--                                      grants only (no DELETE, no DDL, no ownership).
--   backup_role    (dailydigest_prod_backup)    LOGIN, a member of pg_read_all_data: can read
--                                      everything for pg_dump and write nothing.
--   database       (dailydigest_prod)  PUBLIC has no access; only the three logins connect.
--
-- RUN docs/operations/cutover.md STEP 4a (the pg_hba.conf isolation) RIGHT AFTER THIS SCRIPT. The
-- runtime login is a member of privilege_role, and where that role is also a LOGIN with CONNECT on
-- other databases (the development login on the VPS), the membership inherits that access;
-- REVOKE ... FROM PUBLIC below does not remove it. Only pg_hba.conf rules do.
--
-- No superuser, CREATEDB, CREATEROLE, REPLICATION or BYPASSRLS is granted to anyone, and
-- nothing is dropped or altered: every CREATE fails (and ON_ERROR_STOP stops the script) if the
-- thing already exists.

\set ON_ERROR_STOP on
\if :{?database}       \else \set database       dailydigest_prod         \endif
\if :{?migrate_role}   \else \set migrate_role   dailydigest_prod_migrate \endif
\if :{?runtime_role}   \else \set runtime_role   dailydigest_prod_app     \endif
\if :{?backup_role}    \else \set backup_role    dailydigest_prod_backup  \endif
\if :{?privilege_role} \else \set privilege_role dailydigest_app          \endif

SELECT NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'privilege_role') AS make_privilege_role
\gset
\if :make_privilege_role
CREATE ROLE :"privilege_role" NOLOGIN
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;
\endif

CREATE ROLE :"migrate_role" LOGIN CONNECTION LIMIT 2
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

-- Three connections are the most one command uses (the lock session, the work, telemetry);
-- the importer uses one. Ten leaves room for status and health checks.
CREATE ROLE :"runtime_role" LOGIN CONNECTION LIMIT 10 IN ROLE :"privilege_role"
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

CREATE ROLE :"backup_role" LOGIN CONNECTION LIMIT 2 IN ROLE pg_read_all_data
    NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS;

CREATE DATABASE :"database" OWNER :"migrate_role" TEMPLATE template0 ENCODING 'UTF8';

REVOKE ALL ON DATABASE :"database" FROM PUBLIC;
GRANT CONNECT ON DATABASE :"database" TO :"runtime_role", :"backup_role";

\echo
\echo created database :database
\echo logins: :migrate_role (owner, DDL), :runtime_role (DML only), :backup_role (read-only)
\echo 'next: set a password for each login with \\password, write the passfiles, then do cutover step 4a (pg_hba).'
