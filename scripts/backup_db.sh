#!/usr/bin/env bash
set -euo pipefail

# Mutabi PostgreSQL Automated Backup Script
# Usage: ./scripts/backup_db.sh [backup_dir]

BACKUP_DIR="${1:-./backups}"
RETENTION_DAYS="${BACKUP_RETENTION_DAYS:-14}"
TIMESTAMP="$(date +%Y%m%d_%H%M%S)"
CONTAINER_NAME="${POSTGRES_CONTAINER:-nexus_db}"
DB_USER="${POSTGRES_USER:-nexus_user}"
DB_NAME="${POSTGRES_DB:-nexus_crm}"

mkdir -p "$BACKUP_DIR"
OUT_FILE="${BACKUP_DIR}/${DB_NAME}_${TIMESTAMP}.sql.gz"

if command -v docker >/dev/null 2>&1 && docker ps --format '{{.Names}}' | grep -qx "$CONTAINER_NAME"; then
    docker exec "$CONTAINER_NAME" pg_dump -U "$DB_USER" -d "$DB_NAME" --no-owner --no-privileges | gzip > "$OUT_FILE"
elif command -v pg_dump >/dev/null 2>&1; then
    pg_dump "${DATABASE_URL_SYNC:-postgresql://${DB_USER}@127.0.0.1:5433/${DB_NAME}}" --no-owner --no-privileges | gzip > "$OUT_FILE"
else
    echo "Error: neither running container '$CONTAINER_NAME' nor local 'pg_dump' was found." >&2
    exit 1
fi

find "$BACKUP_DIR" -type f -name "${DB_NAME}_*.sql.gz" -mtime +"$RETENTION_DAYS" -delete
echo "Backup created: $OUT_FILE"
