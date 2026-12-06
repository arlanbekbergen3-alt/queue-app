#!/usr/bin/env bash
set -u
PREFIX="${1:?prefix}"
ROUNDS="${ROUNDS:-2}"
SESSIONS="${SESSIONS:-6}"
STUDENTS="${STUDENTS:-100}"
DIR="$(cd "$(dirname "$0")" && pwd)"

for round in $(seq 1 "$ROUNDS"); do
  IMAGE=ql_app:before SESSIONS=$SESSIONS STUDENTS=$STUDENTS \
    bash "$DIR/inv_run.sh" "$PREFIX-before-r$round"
  IMAGE=ql_app:after SESSIONS=$SESSIONS STUDENTS=$STUDENTS \
    EXTRA_ENV="-e DB_POOL_PRE_PING=false" \
    bash "$DIR/inv_run.sh" "$PREFIX-after-r$round"
done

python "$DIR/inv_summary.py" $(ls "$DIR/results/inv" | sed -n "s/^\($PREFIX-.*\)-summary.json$/\1/p" | sort)
