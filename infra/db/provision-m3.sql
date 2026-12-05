\set ON_ERROR_STOP on
\getenv rail_password DUESPAN_RAIL_PASSWORD
\getenv worker_password DUESPAN_WORKER_PASSWORD
SELECT 'CREATE ROLE duespan_rail LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'duespan_rail') \gexec
SELECT 'CREATE ROLE duespan_worker LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname = 'duespan_worker') \gexec
ALTER ROLE duespan_rail PASSWORD :'rail_password';
ALTER ROLE duespan_worker PASSWORD :'worker_password';
REVOKE duespan_runtime FROM duespan_worker;
GRANT duespan_worker TO duespan_migrator;
