#!/bin/sh
# Sourced by the PostgreSQL image for an empty data directory.
(
    set -eu
    export DUESPAN_MIGRATION_PASSWORD="$(cat /run/secrets/migration_password)"
    export DUESPAN_RUNTIME_PASSWORD="$(cat /run/secrets/runtime_password)"
    export DUESPAN_RAIL_PASSWORD="$(cat /run/secrets/rail_password)"
    export DUESPAN_WORKER_PASSWORD="$(cat /run/secrets/worker_password)"
    psql --no-psqlrc --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" \
        --file /opt/duespan/init.sql --file /opt/duespan/provision-m3.sql \
        --command 'ALTER ROLE duespan_migrator NOCREATEDB'
)
