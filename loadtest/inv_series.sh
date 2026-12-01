#!/usr/bin/env bash
set -u

PREFIX="${1:?prefix}"
ROUNDS="${ROUNDS:-2}"
DIR="$(cd "$(dirname "$0")" && pwd)"
STATE="$DIR/results/inv/$PREFIX-machine.txt"
mkdir -p "$DIR/results/inv"

{
  date -Iseconds
  docker info --format 'docker: {{.NCPU}} cpu, {{.MemTotal}} bytes'
  powershell -NoProfile -Command "\$o=Get-CimInstance Win32_OperatingSystem; 'free_mb=' + [int](\$o.FreePhysicalMemory/1024) + ' total_mb=' + [int](\$o.TotalVisibleMemorySize/1024)"
  powershell -NoProfile -Command "(Get-CimInstance Win32_PerfFormattedData_PerfOS_Processor -Filter \"Name='_Total'\").PercentProcessorTime" | sed 's/^/host_cpu_percent=/'
  powershell -NoProfile -Command "Get-Process | Group-Object Name | Sort-Object Count -Descending | Select-Object -First 15 | ForEach-Object { \$_.Name + ' x' + \$_.Count }"
} > "$STATE" 2>&1

run() {
  local label="$1"
  shift
  echo "== $label $*"
  env "$@" bash "$DIR/inv_run.sh" "$label" || echo "$label failed with $?"
  sleep 10
}

for round in $(seq 1 "$ROUNDS"); do
  run "$PREFIX-s3-r$round" SESSIONS=3 STUDENTS=100
  run "$PREFIX-s6-r$round" SESSIONS=6 STUDENTS=100
  run "$PREFIX-s6pin-r$round" SESSIONS=6 STUDENTS=100 APP_CPUSET=0-1 PG_CPUSET=2-3 K6_CPUSET=4-7
  run "$PREFIX-s6pool60-r$round" SESSIONS=6 STUDENTS=100 EXTRA_ENV="-e DB_POOL_SIZE=60"
  run "$PREFIX-s10-r$round" SESSIONS=10 STUDENTS=60
done
run "$PREFIX-s6spy" SESSIONS=6 STUDENTS=100 SPY=1

python "$DIR/inv_summary.py" $(ls "$DIR/results/inv" | sed -n "s/^\($PREFIX-.*\)-summary.json$/\1/p" | sort)
