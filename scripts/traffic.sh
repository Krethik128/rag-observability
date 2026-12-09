#!/usr/bin/env bash
# Generate real traffic: upload the sample docs (plus one unsupported file), wait until ready,
# then ask answerable and unanswerable questions. Usage: scripts/traffic.sh [rounds] [provider]
set -u
API=${API:-http://localhost:8000}
ROUNDS=${1:-3}
PROVIDER=${2:-}
cd "$(dirname "$0")/.."
for f in samples/*.md; do curl -s -X POST -F "file=@$f" "$API/documents" >/dev/null; done
printf 'unsupported' > /tmp/bad.xyz; curl -s -X POST -F "file=@/tmp/bad.xyz" "$API/documents" >/dev/null
for i in $(seq 60); do
  n=$(curl -s "$API/documents" | grep -o '"status":"ready"' | wc -l)
  [ "$n" -ge "$(ls samples/*.md | wc -l)" ] && break; sleep 3
done
QS=("How many moons does Mars have?" "How long should I brew pour-over coffee?" "How often should I lubricate a bicycle chain?" "What is the capital of Atlantis?" "Who won the 2030 world cup?")
for r in $(seq "$ROUNDS"); do
  for q in "${QS[@]}"; do
    body="{\"question\": \"$q\""; [ -n "$PROVIDER" ] && body="$body, \"provider\": \"$PROVIDER\""; body="$body}"
    curl -s -o /dev/null -w "%{http_code} %{time_total}s  $q\n" -X POST "$API/ask" -H 'content-type: application/json' -d "$body"
  done
done
