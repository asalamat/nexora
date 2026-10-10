#!/bin/bash
# Puts THIS snapshot back. Lives inside every snapshot so restoring never depends on remembering how.
set -eu
SNAP="$(cd "$(dirname "$0")" && pwd)"
NX="${NEXORA_HOME:-$HOME/nexora}"
HERMES="${HERMES_HOME:-$HOME/.hermes}"
echo "Restoring $SNAP into $NX and $HERMES"
read -r -p "This overwrites current files with the snapshot's. Type yes to go on: " A
[ "$A" = "yes" ] || { echo "Nothing changed."; exit 1; }
WAS=0
systemctl --user is-active --quiet nexora-api.service && { WAS=1; systemctl --user stop nexora-api.service; }
rsync -a --exclude secrets.env "$SNAP/data/" "$NX/data/"
rm -f "$NX/data/nexora.db-wal" "$NX/data/nexora.db-shm"
[ -f "$SNAP/dashboard.html" ] && cp -p "$SNAP/dashboard.html" "$NX/dashboard.html"
for D in "$SNAP"/hermes/*/; do
  N="$(basename "$D")"; T="$HERMES"; [ "$N" != default ] && T="$HERMES/profiles/$N"
  [ -d "$T" ] || { echo "skipping $N: that profile no longer exists"; continue; }
  rsync -a --exclude skills "$D" "$T/"
  [ -d "$D/skills" ] && rsync -a "$D/skills/" "$T/skills/"
  # The fact memory is Hermes' own live database: it is restored NEXT to the real one, never over it.
  [ -f "$D/memory_store.db" ] && { cp "$D/memory_store.db" "$T/memory_store.db.restored"; echo "$N: fact memory saved as $T/memory_store.db.restored (stop the gateway and swap it in by hand if you want it live)"; }
done
VAULT="${NEXORA_VAULT:-$HOME/ObsidianVault/Hermes}"
[ -d "$SNAP/vault" ] && { mkdir -p "$VAULT"; rsync -a "$SNAP/vault/" "$VAULT/"; }
[ "$WAS" = 1 ] && systemctl --user start nexora-api.service
echo "Restored."
