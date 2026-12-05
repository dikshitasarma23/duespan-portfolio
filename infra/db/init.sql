\set ON_ERROR_STOP on
\getenv migration_password DUESPAN_MIGRATION_PASSWORD
\getenv runtime_password DUESPAN_RUNTIME_PASSWORD

CREATE ROLE duespan_runtime LOGIN PASSWORD :'runtime_password';
CREATE ROLE duespan_migrator LOGIN CREATEDB PASSWORD :'migration_password';
CREATE ROLE duespan_ledger_owner NOLOGIN;
GRANT duespan_runtime, duespan_ledger_owner TO duespan_migrator;
ALTER DATABASE duespan OWNER TO duespan_migrator;
