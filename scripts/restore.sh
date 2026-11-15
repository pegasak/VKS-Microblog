#!/usr/bin/env bash
# ============================================================
#  Этап 5. Восстановление PostgreSQL из дампа.
#
#  Использование:  bash scripts/restore.sh backups/microblog_YYYYmmdd_HHMMSS.dump
# ============================================================
set -euo pipefail

CONTAINER="${PG_CONTAINER:-postgres}"
DB="${PG_DB:-microblog}"
USER="${PG_USER:-app}"

FILE="${1:?Укажите файл дампа: bash scripts/restore.sh backups/<файл>.dump}"
[ -f "$FILE" ] || { echo "Файл не найден: $FILE"; exit 1; }

echo "Восстанавливаю '$DB' из '$FILE' (существующие объекты будут пересозданы)..."
docker exec -i "$CONTAINER" pg_restore -U "$USER" -d "$DB" --clean --if-exists < "$FILE"

echo "Готово. Проверьте данные:"
echo "  docker exec -it $CONTAINER psql -U $USER -d $DB -c 'SELECT count(*) FROM posts;'"
