#!/usr/bin/env bash
# Before/after comparison of the 6 x 100 lesson (DECISIONS.md, item 54), same method as the
# inv1201b series: inv_run.sh with the in-process probe, runs alternated so that machine
# noise hits both variants alike.
#
#   docker build -t ql_app:before <checkout of the old commit>
#   docker build -t ql_app:after .
#   ROUNDS=2 bash loadtest/compare_series.sh cmp1202
#
# "after" runs with the production setting DB_POOL_PRE_PING=false. Needs 2 GB of free memory
# per run (inv_run.sh refuses to start otherwise): close the browser and the IDE first.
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
