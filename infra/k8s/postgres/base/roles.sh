#!/bin/bash
# One role and one database per file in /run/roles; the file holds the password.
# Postgres runs this once on an empty volume. Running it again only adds what is missing.
set -euo pipefail
for file in /run/roles/*; do
  role=$(basename "$file")
  [ "$role" = postgres ] && continue
  psql -U postgres -v ON_ERROR_STOP=1 -v role="$role" -v password="$(cat "$file")" <<'SQL'
SELECT NOT EXISTS (SELECT FROM pg_roles WHERE rolname = :'role') AS missing \gset
\if :missing
CREATE ROLE :"role" LOGIN PASSWORD :'password';
CREATE DATABASE :"role" OWNER :"role";
REVOKE CONNECT ON DATABASE :"role" FROM PUBLIC;
\endif
SQL
done
if [ -f /run/roles/rag_mcp ]; then
  psql -U postgres -d rag_mcp -v ON_ERROR_STOP=1 -c 'CREATE EXTENSION IF NOT EXISTS vector'
fi
