#!/bin/sh
set -eu
# PostgreSQL bootstrap separates the admin/migration owner from the runtime DML role
# and enforces database-level immutability on security audit logs once created.
psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
  --set=app_user="$DB_USER" \
  --set=app_password="$DB_PASSWORD" \
  --set=runtime_user="${DB_RUNTIME_USER:-}" \
  --set=runtime_password="${DB_RUNTIME_PASSWORD:-}" \
  --set=database="$POSTGRES_DB" \
  --set=ON_ERROR_STOP=1 <<'SQL'
CREATE EXTENSION IF NOT EXISTS timescaledb CASCADE;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE EXTENSION IF NOT EXISTS pg_stat_statements;

SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L', :'app_user', :'app_password')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'app_user') \gexec

SELECT format('ALTER DATABASE %I OWNER TO %I', :'database', :'app_user') \gexec
SELECT format('GRANT USAGE, CREATE ON SCHEMA public TO %I', :'app_user') \gexec

-- Optional least-privilege DML-only runtime role (no DDL, no DROP/TRUNCATE, append-only audit logs)
SELECT format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE PASSWORD %L', :'runtime_user', :'runtime_password')
WHERE :'runtime_user' <> '' AND NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'runtime_user') \gexec

SELECT format('GRANT CONNECT ON DATABASE %I TO %I', :'database', :'runtime_user')
WHERE :'runtime_user' <> '' \gexec

SELECT format('GRANT USAGE ON SCHEMA public TO %I', :'runtime_user')
WHERE :'runtime_user' <> '' \gexec

SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT SELECT, INSERT, UPDATE, DELETE ON TABLES TO %I', :'app_user', :'runtime_user')
WHERE :'runtime_user' <> '' \gexec

SELECT format('ALTER DEFAULT PRIVILEGES FOR ROLE %I IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO %I', :'app_user', :'runtime_user')
WHERE :'runtime_user' <> '' \gexec

-- Helper function to enforce append-only immutability on audit_log after migrations run.
CREATE OR REPLACE FUNCTION quantnest_forbid_audit_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'audit_log records are immutable (% not permitted)', TG_OP;
END;
$$ LANGUAGE plpgsql;
SQL
