#!/usr/bin/env bash
# PII gate for this public repo: scan tracked files + working tree for
# personal or infrastructure data that must never be committed.
# Usage: scripts/check_pii.sh   (nonzero exit = hits found)
#
# Note: pattern literals are built by concatenation so this script does
# not match its own contents. Add private extra patterns (client names,
# domains) to scripts/pii-patterns.local.txt, one regex per line; that
# file is gitignored and never scanned.

set -euo pipefail
cd "$(dirname "$0")/.."

SELF_REL="scripts/check_pii.sh"
SELF_ABS="$(pwd)/${SELF_REL}"
LOCAL_PATTERNS="scripts/pii-patterns.local.txt"

# Core patterns (private hosts/paths, credential shapes)
P2="/home/[a-z]"                                                               # unix home paths
P3="(192\.168\.|10\.[0-9]+\.|172\.(1[6-9]|2[0-9]|3[01])\.)[0-9]"        # private IPs
# token/secret shapes (PCRE, needs -P): 40+ char base64-ish word that also
# contains a digit, OR a 38+ run with '=' base64 padding. The digit clause
# stops 40-letter class names (sherpa's OfflineSpeakerSegmentation...) from
# false-tripping; padding branch catches digit-free base64 tails (12-08).
P4="\\b(?=[A-Za-z0-9+/]{40,}\\b)(?=[A-Za-z0-9+/]*[0-9])[A-Za-z0-9+/]{40,}\\b|[A-Za-z0-9+/]{38,}={1,2}\\b"
P5="g[hp]_[A-Za-z0-9]{30,}"                                                    # provider key prefixes

fail=0
# Everything git would consider committing (tracked + untracked-not-ignored).
# Honors .gitignore by design: local.properties, build trees and keystores
# are legitimately ignored personal artifacts; anything committable is scanned.
files=$(git ls-files --cached --others --exclude-standard 2>/dev/null)

# email-shaped strings minus placeholder domains (checked separately:
# POSIX ERE has no lookahead)
out=$(echo "$files" | grep -v -e check_pii -e gradlew | xargs -r grep -IHnoE \
  "[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}" 2>/dev/null \
  | grep -vE "@(example\.com|test\.|email\.com)" \
  | grep -v "this@" || true)   # Kotlin label syntax: this@foo.bar is not an email
if [ -n "$out" ]; then echo "PII HIT (email address):"; echo "$out" | head -20; fail=1; fi

for p in "$P2" "$P3" "$P4" "$P5"; do
  # gradlew: stock Gradle wrapper; its doc URLs trip the token-shape rule.
  # The file is vendor-generated; diff it against any gradle release instead.
  hits=$(echo "$files" | grep -v -e "^${SELF_REL}$" -e "^$SELF_ABS$" \
    -e "^${LOCAL_PATTERNS}$" -e "check_pii" -e "gradlew" || true)
  out=$(echo "$hits" | xargs -r grep -IHnP "$p" 2>/dev/null \
    | grep -v "check_pii" || true)
  if [ -n "$out" ]; then
    echo "PII HIT (pattern $p):"
    echo "$out" | head -20
    fail=1
  fi
done

if [ -f "$LOCAL_PATTERNS" ]; then
  while IFS= read -r lp; do
    [ -z "$lp" ] && continue
    out=$(echo "$files" | grep -v -e "^${SELF_REL}$" -e "check_pii" \
      | xargs -r grep -IHnE "$lp" 2>/dev/null | grep -v check_pii || true)
    if [ -n "$out" ]; then
      echo "PII HIT (local pattern $lp):"
      echo "$out" | head -20
      fail=1
    fi
  done < "$LOCAL_PATTERNS"
fi

if [ "$fail" -ne 0 ]; then
  echo "FAIL: move values to ~/.remembrancer/config.yaml or env, then re-run."
  exit 1
fi
echo "PII check clean."
