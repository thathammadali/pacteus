#!/usr/bin/env bash
set -euo pipefail

if [[ ${EUID} -ne 0 ]]; then
  echo "Run with sudo: sudo bash $0" >&2
  exit 1
fi

PG_USER="${PERSONAL_OS_PG_USER:-personal_os}"
PG_PASS="${PERSONAL_OS_PG_PASSWORD:-personal_os_dev}"
PG_DB="${PERSONAL_OS_PG_DB:-personal_os}"
PG_TEST_DB="${PERSONAL_OS_PG_TEST_DB:-personal_os_test}"

echo "[1/4] Installing postgresql-18-pgvector..."
apt-get update -qq
apt-get install -y postgresql-18-pgvector

echo "[2/4] Ensuring postgresql service is enabled and running..."
systemctl enable --now postgresql

echo "[3/4] Creating role '${PG_USER}' and databases ('${PG_DB}', '${PG_TEST_DB}')..."
su - postgres -c "psql -v ON_ERROR_STOP=1" <<SQL
DO \$\$
BEGIN
  IF NOT EXISTS (SELECT FROM pg_roles WHERE rolname = '${PG_USER}') THEN
    CREATE ROLE ${PG_USER} WITH LOGIN PASSWORD '${PG_PASS}' CREATEDB;
  ELSE
    ALTER ROLE ${PG_USER} WITH LOGIN PASSWORD '${PG_PASS}' CREATEDB;
  END IF;
END
\$\$;
SQL

for dbname in "${PG_DB}" "${PG_TEST_DB}"; do
  su - postgres -c "psql -v ON_ERROR_STOP=1 -c \"DROP DATABASE IF EXISTS \\\"${dbname}\\\";\""
  su - postgres -c "psql -v ON_ERROR_STOP=1 -c \"CREATE DATABASE \\\"${dbname}\\\" OWNER \\\"${PG_USER}\\\";\""
  su - postgres -c "psql -v ON_ERROR_STOP=1 -d \"${dbname}\" -c \"CREATE EXTENSION IF NOT EXISTS vector;\""
done

echo "[4/4] Verifying TCP connectivity and vector extension..."
for dbname in "${PG_DB}" "${PG_TEST_DB}"; do
  PGPASSWORD="${PG_PASS}" psql -h 127.0.0.1 -p 5432 -U "${PG_USER}" -d "${dbname}" \
    -v ON_ERROR_STOP=1 -c "SELECT current_database(), extname FROM pg_extension WHERE extname = 'vector';"
done

echo "PostgreSQL provisioning complete."
