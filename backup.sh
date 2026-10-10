#!/bin/bash
# Snapshot NEXORA's state into ~/nexora-backups/<timestamp>/, hard linked against the previous
# snapshot so twenty of them cost about as much as one. Each snapshot carries a restore.sh.
set -eu
NX="$(cd "$(dirname "$0")" && pwd)"
HERMES="${HERMES_HOME:-$HOME/.hermes}"
ROOT="${NEXORA_BACKUPS:-$HOME/nexora-backups}"
KEEP=30
STAMP="$(date +%Y%m%d-%H%M%S)"
DEST="$ROOT/$STAMP"
mkdir -p "$ROOT"
PREV="$(ls -1d "$ROOT"/20* 2>/dev/null | tail -1 || true)"
LINK=()
[ -n "$PREV" ] && LINK=(--link-dest="$PREV")
mkdir -p "$DEST/data" "$DEST/hermes"

# Our data folder, without the live database (copied properly below) and without
# secrets.env: it sits inside the folder being copied, and a backup is the easiest
# place to leak a key from.
rsync -a "${LINK[@]/%//data}" --exclude 'nexora.db*' --exclude 'secrets.env' "$NX/data/" "$DEST/data/"

# The database is live and in WAL mode: copying the .db alone can catch it mid write.
# sqlite3's own backup API takes a consistent snapshot.
if [ -f "$NX/data/nexora.db" ]; then
  python3 - "$NX/data/nexora.db" "$DEST/data/nexora.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.close(); src.close()
PY
fi

if [ -f "$NX/dashboard.html" ]; then
  # An unchanged 9 MB page is a hard link, a changed one is a copy.
  if [ -n "$PREV" ] && cmp -s "$NX/dashboard.html" "$PREV/dashboard.html"; then ln "$PREV/dashboard.html" "$DEST/dashboard.html"
  else cp -p "$NX/dashboard.html" "$DEST/dashboard.html"; fi
fi

# The editable files of every Hermes profile, and its skills. Not the session
# databases and not the caches.
for P in "$HERMES" "$HERMES"/profiles/*/; do
  [ -d "$P" ] || continue
  P="${P%/}"; NAME="$(basename "$P")"; [ "$P" = "$HERMES" ] && NAME=default
  mkdir -p "$DEST/hermes/$NAME/memories"
  for F in SOUL.md memories/USER.md memories/MEMORY.md; do
    [ -f "$P/$F" ] && cp -p "$P/$F" "$DEST/hermes/$NAME/$F"
  done
  SL=(); [ -n "$PREV" ] && [ -d "$PREV/hermes/$NAME/skills" ] && SL=(--link-dest="$PREV/hermes/$NAME/skills")
  # Long-term fact memory (the holographic store). Opened read-only and copied with sqlite's own backup,
  # because it is live and a plain copy can catch it mid write. Session databases stay excluded.
  if [ -f "$P/memory_store.db" ]; then
    python3 - "$P/memory_store.db" "$DEST/hermes/$NAME/memory_store.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True); dst = sqlite3.connect(sys.argv[2]); src.backup(dst); dst.close(); src.close()
PY
  fi
  SL=(); [ -n "$PREV" ] && [ -d "$PREV/hermes/$NAME/skills" ] && SL=(--link-dest="$PREV/hermes/$NAME/skills")
  [ -d "$P/skills" ] && rsync -a "${SL[@]}" "$P/skills/" "$DEST/hermes/$NAME/skills/"
done

# The notes the agents keep in the Obsidian vault (mission journal, anything they wrote).
VAULT="${NEXORA_VAULT:-$HOME/ObsidianVault/Hermes}"
if [ -d "$VAULT" ]; then
  VL=(); [ -n "$PREV" ] && [ -d "$PREV/vault" ] && VL=(--link-dest="$PREV/vault")
  rsync -a "${VL[@]}" "$VAULT/" "$DEST/vault/"
fi

cp "$NX/restore-template.sh" "$DEST/restore.sh" 2>/dev/null || true
chmod +x "$DEST/restore.sh" 2>/dev/null || true

# Keep the last $KEEP.
ls -1d "$ROOT"/20* | head -n -"$KEEP" | while read -r OLD; do rm -rf "$OLD"; done

echo "wrote $DEST"
echo "  size of this snapshot (hard links counted once): $(du -sh "$DEST" | cut -f1)"
if [ -n "$PREV" ]; then
  A=$(du -sc "$PREV" | tail -1 | cut -f1); B=$(du -sc "$PREV" "$DEST" | tail -1 | cut -f1)
  echo "  new space actually used: $(( (B - A) )) KB"
fi
echo "  snapshots kept: $(ls -1d "$ROOT"/20* | wc -l) (limit $KEEP)"
