#!/bin/sh
# Online backup of instance/site.db plus uploaded logos and avatars.
# Uses sqlite3 .backup when the CLI exists, otherwise Python's sqlite3 backup API.
# Example cron (daily at 03:15, keep 14 copies). Run from the repo root on the host:
#   15 3 * * * cd "$HOME/gemini-meeting-minute-new" && ./scripts/backup.sh >> "$HOME/meeting-minutes-backup.log" 2>&1

set -eu

ROOT=$(CDPATH= cd -- "$(dirname "$0")/.." && pwd)
DB="${MEETING_DB_PATH:-$ROOT/instance/site.db}"
DEST="${1:-${BACKUP_DIR:-$ROOT/backups}}"
KEEP="${BACKUP_KEEP:-14}"
STAMP=$(date +%Y%m%d-%H%M%S)

if [ ! -f "$DB" ]; then
    echo "Database not found: $DB" >&2
    exit 1
fi

mkdir -p "$DEST"
OUT_DB="$DEST/site-$STAMP.db"
FILES="$DEST/files-$STAMP"
mkdir -p "$FILES"

if command -v sqlite3 >/dev/null 2>&1; then
    sqlite3 "$DB" ".backup '$OUT_DB'"
else
    python3 - "$DB" "$OUT_DB" <<'PY'
import sqlite3, sys
src = sqlite3.connect(sys.argv[1])
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
src.close()
dst.close()
PY
fi

copy_tree() {
    src="$1"
    name="$2"
    if [ -d "$src" ]; then
        mkdir -p "$FILES/$name"
        cp -a "$src"/. "$FILES/$name"/
    else
        mkdir -p "$FILES/$name"
    fi
}

copy_tree "$ROOT/static/images/custom" custom
copy_tree "$ROOT/static/images/avatars" avatars

# Rotation. Newest KEEP database snapshots stay; older db files and matching file dirs go.
dbs=$(ls -1 "$DEST"/site-*.db 2>/dev/null | sort || true)
count=$(printf '%s\n' "$dbs" | sed '/^$/d' | wc -l | tr -d ' ')
if [ "$count" -gt "$KEEP" ]; then
    remove_n=$((count - KEEP))
    printf '%s\n' "$dbs" | sed '/^$/d' | head -n "$remove_n" | while IFS= read -r old; do
        base=$(basename "$old" .db)
        stamp=${base#site-}
        rm -f "$old"
        rm -rf "$DEST/files-$stamp"
    done
fi

echo "Backup written: $OUT_DB"
