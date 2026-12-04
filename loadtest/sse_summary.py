"""Table of DRIVER=sse runs (inv_run.sh): latencies from the driver, CPU from docker stats
and, for one process, event loop lag and pool waits from the in-process probe.

    python loadtest/sse_summary.py sse1204-snap-r1 sse1204-nosnap-r1 ...
"""

import csv
import json
import sys
from pathlib import Path

OUT = Path(__file__).resolve().parent / "results" / "inv"


def number(value: str) -> float:
    try:
        return float(value.strip().rstrip("%"))
    except ValueError:
        return 0.0


def app_cpu(label: str) -> tuple[float | None, float | None]:
    path = OUT / f"{label}-docker.csv"
    if not path.exists():
        return None, None
    with path.open(encoding="utf-8") as fh:
        rows = [r for r in csv.DictReader(fh) if r.get("name") == "ql_app"]
    busy = [number(r["cpu"]) / 100 for r in rows if number(r["cpu"]) > 1]
    if not busy:
        return None, None
    return round(sum(busy) / len(busy), 2), round(max(busy), 2)


def probe(label: str) -> dict:
    path = OUT / f"{label}-probe.csv"
    if not path.exists():
        return {}
    with path.open(encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    if not rows:
        return {}
    return {
        "loop_lag_max_ms": round(max(number(r["lag_max_ms"]) for r in rows)),
        "pool_out_max": int(max(number(r["pool_checked_out"]) for r in rows)),
    }


def summarize(label: str) -> dict:
    data = json.loads((OUT / f"{label}-sse.json").read_text(encoding="utf-8"))
    t = data["timings_ms"]
    mean, peak = app_cpu(label)
    errors = sum(data["errors"].values())
    return {
        "label": label,
        "groups": f"{data.get('sessions', 1)}x{data['students']}",
        "rps": data["http_requests_per_second"],
        "p95_join": t["join"]["p95"],
        "p95_me": t["me"]["p95"],
        "p95_next": t["next"]["p95"],
        "p95_done": t["done"]["p95"],
        "prop_p50": t["propagation"]["p50"],
        "prop_p95": t["propagation"]["p95"],
        "teacher_prop_p95": t["teacher_propagation"]["p95"],
        "events": data["counters"]["events"],
        "streams": data["counters"]["stream_opened"],
        "reconnects": data["counters"]["stream_drops"],
        "errors": errors,
        "app_cpu_mean": mean,
        "app_cpu_max": peak,
        **probe(label),
    }


def main(labels: list[str]) -> None:
    table = [summarize(label) for label in labels]
    keys = list(dict.fromkeys(k for row in table for k in row))
    print("| " + " | ".join(keys) + " |")
    print("|" + "---|" * len(keys))
    for row in table:
        print("| " + " | ".join(str(row.get(k, "")) for k in keys) + " |")


if __name__ == "__main__":
    main(sys.argv[1:])
