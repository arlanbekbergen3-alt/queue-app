#!/usr/bin/env bash
# Live lesson with SSE (KNOWN_ISSUES.md, item 46): the k6 series polls /me every 5 s, but the
# real student page holds an SSE stream and polls /me once a minute. Three variants,
# alternated round by round:
#   snap    one process, /me from the live snapshot (the default)
#   nosnap  one process, ME_FROM_SNAPSHOT=false (every /me reads the database)
#   w2      two processes with LIVE_BUS=postgres
#
#   ROUNDS=2 SESSIONS=6 STUDENTS=100 bash loadtest/sse_compare.sh sse1204
set -u
PREFIX="${1:?prefix}"
ROUNDS="${ROUNDS:-2}"
DIR="$(cd "$(dirname "$0")" && pwd)"
COMMON="DRIVER=sse IMAGE=${IMAGE:-ql_app:after} SESSIONS=${SESSIONS:-6} STUDENTS=${STUDENTS:-100}"
COMMON="$COMMON ARRIVAL_SECONDS=${ARRIVAL_SECONDS:-30} POLL_SECONDS=${POLL_SECONDS:-120}"
WORKERS_CMD="uvicorn main:app --host 0.0.0.0 --port 8000 --workers 2"

for round in $(seq 1 "$ROUNDS"); do
  env $COMMON EXTRA_ENV="-e DB_POOL_PRE_PING=false" \
    bash "$DIR/inv_run.sh" "$PREFIX-snap-r$round"
  env $COMMON EXTRA_ENV="-e DB_POOL_PRE_PING=false -e ME_FROM_SNAPSHOT=false" \
    bash "$DIR/inv_run.sh" "$PREFIX-nosnap-r$round"
  env $COMMON EXTRA_ENV="-e DB_POOL_PRE_PING=false -e WEB_WORKERS=2 -e LIVE_BUS=postgres" \
    APP_CMD="$WORKERS_CMD" bash "$DIR/inv_run.sh" "$PREFIX-w2-r$round"
done

python "$DIR/sse_summary.py" $(ls "$DIR/results/inv" | sed -n "s/^\($PREFIX-.*\)-sse.json$/\1/p" | sort)
