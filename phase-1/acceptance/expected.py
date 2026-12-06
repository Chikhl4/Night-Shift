"""Print the report the worker should produce for each batch in a fixture.

Used only to write down expected results for the acceptance plan.
Usage: python expected.py ../synthetic-data/04-multi-5.json
"""
import json
import sys

RULE_VERSION = "v1"
THRESHOLD = 8.0  # rule v1: value >= 8.0 is an alert


def check(batch):
    """Return a list of problems. An empty list means the batch is valid."""
    problems = []
    seen = set()
    for row in batch.get("readings", []):
        rid = row.get("reading_id")
        value = row.get("vibration_mm_s")
        if not rid:
            problems.append("missing reading_id")
        elif rid in seen:
            problems.append(f"duplicate reading_id {rid}")
        seen.add(rid)
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            problems.append(f"{rid}: vibration_mm_s is not a number")
        elif value < 0:
            problems.append(f"{rid}: vibration_mm_s is negative")
    if not batch.get("readings"):
        problems.append("batch has no readings")
    return problems


def report(batch):
    alerts = [r["reading_id"] for r in batch["readings"] if r["vibration_mm_s"] >= THRESHOLD]
    return {
        "team_id": batch["team_id"],
        "batch_id": batch["batch_id"],
        "rule_version": RULE_VERSION,
        "artifact_version": "nightshift-worker:1.0.0",
        "counts": {"normal": len(batch["readings"]) - len(alerts), "alert": len(alerts)},
        "alert_reading_ids": alerts,
    }


for batch in json.load(open(sys.argv[1])):
    problems = check(batch)
    if problems:
        print(json.dumps({"team_id": batch.get("team_id"), "batch_id": batch.get("batch_id"),
                          "status": "rejected", "diagnostics": problems}))
    else:
        result = report(batch)
        if len(result["alert_reading_ids"]) > 10:
            result["alert_reading_ids"] = f"{len(result['alert_reading_ids'])} ids (trimmed for display)"
        print(json.dumps(result))
