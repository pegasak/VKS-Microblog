#!/usr/bin/env bash
# ============================================================
#  Этап 5. Резервное копирование PostgreSQL основного стенда.
#  Делает логический дамп (pg_dump, custom format) в ./backups/.
#
#  Использование:  bash scripts/backup.sh
# ============================================================
set -euo pipefail

CONTAINER="${PG_CONTAINER:-postgres}"
DB="${PG_DB:-microblog}"
USER="${PG_USER:-app}"

DIR="$(cd "$(dirname "$0")/.." && pwd)/backups"
mkdir -p "$DIR"
TS="$(date +%Y%m%d_%H%M%S)"
OUT="$DIR/${DB}_${TS}.dump"

echo "Снимаю дамп базы '$DB' из контейнера '$CONTAINER'..."
docker exec "$CONTAINER" pg_dump -U "$USER" -F c "$DB" > "$OUT"

echo "Готово: $OUT"
ls -lh "$OUT"
