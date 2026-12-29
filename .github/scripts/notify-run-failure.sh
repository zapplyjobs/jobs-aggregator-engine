#!/usr/bin/env bash
# AGG-NOTIFY-TIMEOUT-FROM-INF-1, landed under AGG-AUDIT-SCOPE-1 (J6): the failure post of fetch-jobs.yml.
#
# The step runs on every job conclusion; this script exits 0 on a success and posts on a failure or
# on a cancellation, which is what a time-out looks like to the job (timeout-minutes: 20). Before
# 2026-12-28 the step ran on failure() only, so a time-out posted nothing (the 12-22 run).
# A refused or unanswered post fails the step, by the precedent of INF's dump job: the silence
# this script exists to end must not come back unnoticed.
#
# From the workflow:
#   JOB_STATUS=<success|failure|cancelled> DISCORD_TOKEN=... CHANNEL_ID=... RUN_URL=... \
#   FETCH_LOG=.github/logs/fetch.log bash .github/scripts/notify-run-failure.sh
# CURL names the client (a stand-in in the tests); it prints the HTTP status on stdout.
set -uo pipefail

STATUS="${JOB_STATUS:-}"
RUN_URL="${RUN_URL:-}"
LOG="${FETCH_LOG:-.github/logs/fetch.log}"

if [ "$STATUS" = "success" ]; then
  echo "notify: the job succeeded; nothing to post"
  exit 0
fi

echo "notify: job status ${STATUS:-unknown}"
echo "Last 30 lines of the fetch log:"
tail -30 "$LOG" 2>/dev/null || echo "(no log file at $LOG)"

# What a reader needs first: whether the aggregator submodule came out whole.
DETAIL=""
if [ -d ".github/scripts/aggregator" ]; then
  FC=$(find .github/scripts/aggregator -type f 2>/dev/null | wc -l | tr -d ' ')
  if [ "$FC" -lt 30 ]; then DETAIL="Aggregator submodule: only $FC files."; fi
  for f in company-list.json tag-engine.js workday.js; do
    if ! find .github/scripts/aggregator -name "$f" -type f -print -quit 2>/dev/null | grep -q .; then
      DETAIL="${DETAIL} Missing: $f."
    fi
  done
else
  DETAIL="Aggregator submodule directory MISSING."
fi
TS=$(date -u +%Y-%m-%dT%H:%M:%SZ)
case "$STATUS" in
  cancelled) KIND="Pipeline run cancelled or timed out" ;;
  *) KIND="Pipeline Failure" ;;
esac
MSG=$(printf '🚨 **%s**\n%s\n• Run: %s\n• Time: %s' "$KIND" "${DETAIL:-Check logs.}" "$RUN_URL" "$TS")
PAYLOAD=$(node -e 'process.stdout.write(JSON.stringify({ content: process.argv[1] }))' "$MSG")
HTTP=$("${CURL:-curl}" -s -o /dev/null -w '%{http_code}' -X POST "https://discord.com/api/v10/channels/${CHANNEL_ID}/messages" \
  -H "Authorization: Bot ${DISCORD_TOKEN}" \
  -H "Content-Type: application/json" \
  -d "$PAYLOAD" 2>/dev/null || true)
case "$HTTP" in
  2*) echo "notify: posted (${HTTP})"; exit 0 ;;
esac
echo "notify: the post was refused or unanswered (HTTP ${HTTP:-none}); failing the step so the silence is seen"
exit 1
