#!/usr/bin/env bash
# Usage: PGHOST=... PGPORT=... PGUSER=postgres scripts/run_sql_tests.sh
# Creates a throwaway database, applies core migrations, runs the DB tests.
set -euo pipefail
DB=procura_test_$$
psql -qd postgres -c "CREATE DATABASE $DB"
trap 'psql -qd postgres -c "DROP DATABASE IF EXISTS $DB" >/dev/null' EXIT
psql -qd "$DB" -v ON_ERROR_STOP=1 -f "$(dirname "$0")/../migrations/001_init.sql"
psql -qd "$DB" -v ON_ERROR_STOP=1 -f "$(dirname "$0")/../tests/sql/isolation_test.sql"
