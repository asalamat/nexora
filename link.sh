#!/bin/sh
# Prints the one tap sign in link. The token stays valid and the cookie it sets keeps the phone signed in.
# Usage: link.sh [base-url]   e.g. link.sh https://machine.tailnet.ts.net:8443
BASE="${1:-http://127.0.0.1:8800}"
DIR="$(cd "$(dirname "$0")" && pwd)"
T="${NEXORA_TOKEN:-$(cat "$DIR/.nexora-secrets" 2>/dev/null)}"
[ -n "$T" ] || { echo "No token yet: start the server once with NEXORA_AUTH=on" >&2; exit 1; }
echo "$BASE/?k=$T"
