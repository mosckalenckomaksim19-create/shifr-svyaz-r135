#!/bin/sh
(
    set -eu
    psql --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" -v ON_ERROR_STOP=1 \
        -v mm_password="$MM_DB_PASSWORD" -v handoff_password="$HANDOFF_DB_PASSWORD" <<'SQL'
CREATE ROLE mattermost LOGIN PASSWORD :'mm_password';
CREATE DATABASE mattermost OWNER mattermost;
CREATE ROLE handoff LOGIN PASSWORD :'handoff_password';
CREATE DATABASE handoff OWNER handoff;
REVOKE CONNECT ON DATABASE mattermost FROM PUBLIC;
REVOKE CONNECT ON DATABASE handoff FROM PUBLIC;
SQL
)
