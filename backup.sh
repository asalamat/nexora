#!/bin/bash
# Snapshot NEXORA's state into ~/nexora-backups/<timestamp>/, hard linked against the previous
# snapshot so twenty of them cost about as much as one. Each snapshot carries a restore.sh.
#
# One company is one data folder, one Hermes home and one vault. The first company keeps the original
# layout (data/, hermes/, vault/ at the top of the snapshot); every other company sits under
# companies/<slug>/ with the same three folders, and the company list is saved as companies.json.
set -eu
NX="$(cd "$(dirname "$0")" && pwd)"
HERMES="${HERMES_HOME:-$HOME/.hermes}"
VAULT="${NEXORA_VAULT:-$HOME/ObsidianVault/Hermes}"
COMPANIES="${NEXORA_COMPANIES:-$HOME/nexora-companies}"
ROOT="${NEXORA_BACKUPS:-$HOME/nexora-backups}"
KEEP=30
STAMP="$(date +%Y%m%d-%H%M%S)"
DEST="$ROOT/$STAMP"
mkdir -p "$ROOT"
PREV="$(ls -1d "$ROOT"/20* 2>/dev/null | tail -1 || true)"

# snap <folder inside the snapshot, empty for the first company> <nexora data> <hermes home> <vault>
snap() {
  local SUB="$1" DATAD="$2" HM="$3" VLT="$4"
  local OUT="$DEST${SUB:+/$SUB}" PRV=""
  [ -n "$PREV" ] && PRV="$PREV${SUB:+/$SUB}"
  local LINK=(); [ -n "$PRV" ] && [ -d "$PRV/data" ] && LINK=(--link-dest="$PRV/data")
  mkdir -p "$OUT/data" "$OUT/hermes"

  # The data folder, without the live database (copied properly below) and without secrets.env: it sits
  # inside the folder being copied, and a backup is the easiest place to leak a key from.
  [ -d "$DATAD" ] && rsync -a "${LINK[@]}" --exclude 'nexora.db*' --exclude 'secrets.env' "$DATAD/" "$OUT/data/"

  # The database is live and in WAL mode: copying the .db alone can catch it mid write.
  # sqlite3's own backup API takes a consistent snapshot.
  if [ -f "$DATAD/nexora.db" ]; then
    python3 - "$DATAD/nexora.db" "$OUT/data/nexora.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True)
dst = sqlite3.connect(sys.argv[2])
src.backup(dst)
dst.close(); src.close()
PY
  fi

  # The editable files of every Hermes profile, and its skills. Not the session databases and not the caches.
  local P NAME F SL
  for P in "$HM" "$HM"/profiles/*/; do
    [ -d "$P" ] || continue
    P="${P%/}"; NAME="$(basename "$P")"; [ "$P" = "$HM" ] && NAME=default
    mkdir -p "$OUT/hermes/$NAME/memories"
    for F in SOUL.md config.yaml memories/USER.md memories/MEMORY.md; do
      [ -f "$P/$F" ] && cp -p "$P/$F" "$OUT/hermes/$NAME/$F"
    done
    # Long-term fact memory (the holographic store). Opened read-only and copied with sqlite's own backup,
    # because it is live and a plain copy can catch it mid write. Session databases stay excluded.
    if [ -f "$P/memory_store.db" ]; then
      python3 - "$P/memory_store.db" "$OUT/hermes/$NAME/memory_store.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True); dst = sqlite3.connect(sys.argv[2]); src.backup(dst); dst.close(); src.close()
PY
    fi
    # The task board (cards, runs, history) of the company, kept in the main Hermes home.
    if [ "$P" = "$HM" ] && [ -f "$P/kanban.db" ]; then
      python3 - "$P/kanban.db" "$OUT/hermes/$NAME/kanban.db" <<'PY'
import sqlite3, sys
src = sqlite3.connect("file:%s?mode=ro" % sys.argv[1], uri=True); dst = sqlite3.connect(sys.argv[2]); src.backup(dst); dst.close(); src.close()
PY
    fi
    SL=(); [ -n "$PRV" ] && [ -d "$PRV/hermes/$NAME/skills" ] && SL=(--link-dest="$PRV/hermes/$NAME/skills")
    [ -d "$P/skills" ] && rsync -a "${SL[@]}" "$P/skills/" "$OUT/hermes/$NAME/skills/"
  done

  # The notes the agents keep in the Obsidian vault (mission journal, anything they wrote).
  if [ -d "$VLT" ]; then
    local VL=(); [ -n "$PRV" ] && [ -d "$PRV/vault" ] && VL=(--link-dest="$PRV/vault")
    rsync -a "${VL[@]}" "$VLT/" "$OUT/vault/"
  fi
}

mkdir -p "$DEST"
snap "" "$NX/data" "$HERMES" "$VAULT"

if [ -f "$NX/dashboard.html" ]; then
  # An unchanged 9 MB page is a hard link, a changed one is a copy.
  if [ -n "$PREV" ] && cmp -s "$NX/dashboard.html" "$PREV/dashboard.html"; then ln "$PREV/dashboard.html" "$DEST/dashboard.html"
  else cp -p "$NX/dashboard.html" "$DEST/dashboard.html"; fi
fi

# Every other company: <root>/<slug>/{data,hermes,vault}. companies.json is the list of them.
if [ -f "$COMPANIES/companies.json" ]; then
  cp -p "$COMPANIES/companies.json" "$DEST/companies.json"
  python3 - "$COMPANIES/companies.json" <<'PY' | while read -r SLUG; do
import json, re, sys
for slug in json.load(open(sys.argv[1])):
    if re.fullmatch(r"[a-z0-9][a-z0-9-]{1,31}", slug) and slug != "main":
        print(slug)
PY
    [ -d "$COMPANIES/$SLUG" ] && snap "companies/$SLUG" "$COMPANIES/$SLUG/data" "$COMPANIES/$SLUG/hermes" "$COMPANIES/$SLUG/vault"
  done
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
echo "  companies: main$(ls -1d "$DEST"/companies/*/ 2>/dev/null | xargs -r -n1 basename | sed 's/^/, /' | tr -d '\n')"
