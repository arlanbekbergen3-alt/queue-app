import csv
import json
import statistics
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent / "results" / "inv"
NAMES = ["join", "me", "queue", "grade"]


def rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with path.open(newline="") as handle:
        return [row for row in csv.DictReader(handle) if row]


def number(value: str) -> float:
    try:
        return float(value.strip().rstrip("%"))
    except (ValueError, AttributeError):
        return 0.0


def active(probe: list[dict]) -> list[dict]:
    busy = [row for row in probe if number(row["pool_wait_n"]) > 0]
    if not busy:
        return probe
    first = probe.index(busy[0])
    last = probe.index(busy[-1])
    return probe[first : last + 1]


def summarize(label: str) -> dict:
    summary = json.loads((OUT / f"{label}-summary.json").read_text())
    metrics = summary["metrics"]
    result: dict = {"label": label}
    total = metrics["http_req_duration"]
    result["p95_all"] = round(total["p(95)"])
    result["p99_all"] = round(total["p(99)"])
    for name in NAMES:
        metric = metrics.get(f"http_req_duration{{name:{name}}}")
        result[f"p95_{name}"] = round(metric["p(95)"]) if metric else None
    result["fail_pct"] = round(metrics["http_req_failed"]["value"] * 100, 2)
    result["rps"] = round(metrics["http_reqs"]["rate"], 1)

    probe = active(rows(OUT / f"{label}-probe.csv"))
    if probe:
        cpu = [number(row["cpu_fraction"]) for row in probe]
        result["app_cpu_mean"] = round(statistics.mean(cpu), 2)
        result["app_cpu_max"] = round(max(cpu), 2)
        result["loop_lag_p95_max_ms"] = round(max(number(row["lag_p95_ms"]) for row in probe))
        result["loop_lag_max_ms"] = round(max(number(row["lag_max_ms"]) for row in probe))
        result["pool_out_max"] = int(max(number(row["pool_checked_out"]) for row in probe))
        result["pool_waits_over_1ms"] = int(sum(number(row["pool_wait_over_1ms"]) for row in probe))
        result["pool_wait_max_ms"] = round(max(number(row["pool_wait_max_ms"]) for row in probe))

    pg = rows(OUT / f"{label}-pg.csv")
    if pg:
        result["pg_active_max"] = int(max(number(row["active"]) for row in pg))
        result["pg_idle_tx_max"] = int(max(number(row["idle_in_tx"]) for row in pg))
        result["pg_lock_wait_max"] = int(max(number(row["wait_lock"]) for row in pg))
        result["pg_ungranted_max"] = int(max(number(row["ungranted_locks"]) for row in pg))

    docker = rows(OUT / f"{label}-docker.csv")
    pg_cpu = [number(row["cpu"]) for row in docker if row["name"] == "ql_pg"]
    if pg_cpu:
        result["pg_cpu_max_pct"] = round(max(pg_cpu))

    host = [number(row["host_cpu_percent"]) for row in rows(OUT / f"{label}-host.csv")]
    if host:
        result["host_cpu_mean_pct"] = round(statistics.mean(host))
        result["host_cpu_max_pct"] = round(max(host))
    return result


if __name__ == "__main__":
    labels = sys.argv[1:] or sorted(
        path.name.removesuffix("-summary.json") for path in OUT.glob("*-summary.json")
    )
    table = [summarize(label) for label in labels]
    keys = list(dict.fromkeys(key for row in table for key in row))
    print("| " + " | ".join(keys) + " |")
    print("|" + "---|" * len(keys))
    for row in table:
        print("| " + " | ".join(str(row.get(key, "")) for key in keys) + " |")
