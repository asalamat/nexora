#!/bin/bash
# Test backup.sh against a throwaway fixture. Nothing outside a temp dir is read or written.
# Run: bash tests/test-backup.sh
set -eu
SRC="$(cd "$(dirname "$0")/.." && pwd)"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
FAILS=0
ok()   { echo "ok   - $1"; }
fail() { echo "FAIL - $1"; FAILS=$((FAILS + 1)); }
check() { local D="$1"; shift; if "$@"; then ok "$D"; else fail "$D"; fi; }

# Fixture: a copy of the script next to its own data/, plus a Hermes home, vault and one extra company.
NX="$T/nx"; mkdir -p "$NX/data"
cp "$SRC/backup.sh" "$NX/"
echo '#!/bin/bash' > "$NX/restore-template.sh"
echo '<html>v1</html>' > "$NX/dashboard.html"
echo hello > "$NX/data/notes.txt"
echo 'KEY=secret' > "$NX/data/secrets.env"
python3 -c "
import sqlite3
c = sqlite3.connect('$NX/data/nexora.db'); c.execute('create table t(x)'); c.execute('insert into t values (42)'); c.commit()"

H="$T/hermes"; mkdir -p "$H/memories" "$H/skills/s1" "$H/profiles/alice/memories"
echo soul > "$H/SOUL.md"; echo mem > "$H/memories/MEMORY.md"; echo skill > "$H/skills/s1/SKILL.md"
echo asoul > "$H/profiles/alice/SOUL.md"
echo session > "$H/state.db"
V="$T/vault"; mkdir -p "$V"; echo journal > "$V/journal.md"

C="$T/companies"; mkdir -p "$C/acme/data" "$C/acme/hermes" "$C/acme/vault"
echo '{"main":{},"acme":{},"../evil":{}}' > "$C/companies.json"
echo acme > "$C/acme/data/a.txt"

export HERMES_HOME="$H" NEXORA_VAULT="$V" NEXORA_COMPANIES="$C" NEXORA_BACKUPS="$T/out"

bash "$NX/backup.sh" > "$T/run1.log"
S1="$(ls -1d "$T"/out/20* | tail -1)"

check "data copied"                  test "$(cat "$S1/data/notes.txt")" = hello
check "secrets.env excluded"         test ! -e "$S1/data/secrets.env"
check "database snapshot is valid"   test "$(sqlite3 "$S1/data/nexora.db" 'select x from t' 2>/dev/null || python3 -c "import sqlite3;print(sqlite3.connect('$S1/data/nexora.db').execute('select x from t').fetchone()[0])")" = 42
check "default SOUL.md copied"       test "$(cat "$S1/hermes/default/SOUL.md")" = soul
check "default MEMORY.md copied"     test "$(cat "$S1/hermes/default/memories/MEMORY.md")" = mem
check "profile SOUL.md copied"       test "$(cat "$S1/hermes/alice/SOUL.md")" = asoul
check "skills copied"                test -f "$S1/hermes/default/skills/s1/SKILL.md"
check "session db excluded"          test ! -e "$S1/hermes/default/state.db"
check "vault copied"                 test "$(cat "$S1/vault/journal.md")" = journal
check "dashboard copied"             test -f "$S1/dashboard.html"
check "companies.json saved"         test -f "$S1/companies.json"
check "company data under companies/" test "$(cat "$S1/companies/acme/data/a.txt")" = acme
check "unsafe slug skipped"          test ! -e "$S1/companies/../evil"
check "restore.sh present, executable" test -x "$S1/restore.sh"

# Second snapshot: unchanged files must be hard links to the first.
sleep 1
bash "$NX/backup.sh" > "$T/run2.log"
S2="$(ls -1d "$T"/out/20* | tail -1)"
check "second snapshot is a new dir" test "$S1" != "$S2"
check "unchanged file hard linked"   test "$(stat -c %i "$S1/data/notes.txt")" = "$(stat -c %i "$S2/data/notes.txt")"
check "unchanged dashboard hard linked" test "$(stat -c %i "$S1/dashboard.html")" = "$(stat -c %i "$S2/dashboard.html")"
check "company file hard linked"     test "$(stat -c %i "$S1/companies/acme/data/a.txt")" = "$(stat -c %i "$S2/companies/acme/data/a.txt")"

# Retention: with 35 snapshots present, only the newest 30 survive.
for i in $(seq 1 33); do mkdir -p "$T/out/2000010100$(printf %02d "$i")00"; done
sleep 1
bash "$NX/backup.sh" > "$T/run3.log"
check "retention keeps 30"           test "$(ls -1d "$T"/out/20* | wc -l)" = 30
check "newest snapshot survives"     test -d "$(ls -1d "$T"/out/20* | tail -1)/data"

echo
if [ "$FAILS" -eq 0 ]; then echo "all passed"; else echo "$FAILS failed"; exit 1; fi
