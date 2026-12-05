#!/bin/sh
set -eu

DUESPAN_SECRET_KEY=$(cat /run/secrets/django_key)
DB_PASSWORD=$(cat /run/secrets/db_password)
: "${DUESPAN_SECRET_KEY:?Empty Django key}" "${DB_PASSWORD:?Empty database password}"
export DUESPAN_SECRET_KEY DB_PASSWORD
if [ -r /run/secrets/rail_password ]; then
    DUESPAN_RAIL_PASSWORD=$(cat /run/secrets/rail_password)
    : "${DUESPAN_RAIL_PASSWORD:?Empty rail password}"
    export DUESPAN_RAIL_PASSWORD
fi
if [ -r /run/secrets/fixture_password ]; then
    DUESPAN_FIXTURE_PASSWORD=$(cat /run/secrets/fixture_password)
    : "${DUESPAN_FIXTURE_PASSWORD:?Empty fixture password}"
    export DUESPAN_FIXTURE_PASSWORD
fi
exec "$@"
