"""Read-only checks for an approved maintenance change plan."""

import argparse
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from itertools import combinations
import json
from pathlib import Path
import re
import sys

FIELDS = {
    "id", "title", "approval_ref", "owner", "assets", "impact",
    "start", "end", "rollback", "depends_on",
}
STAMP = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:Z|[+-](?:[01]\d|2[0-3]):[0-5]\d)")
MAX_CHANGES = 500
MAX_BYTES = 2_000_000


@dataclass(frozen=True)
class Change:
    id: str
    title: str
    approval_ref: str
    owner: str
    assets: tuple
    impact: str
    start: datetime
    end: datetime
    trigger: str
    steps: tuple
    rollback_minutes: int
    depends_on: tuple


def object_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"duplicate JSON key: {key}")
        result[key] = value
    return result


def read_plan(path):
    with path.open("rb") as source:
        raw = source.read(MAX_BYTES + 1)
    if len(raw) > MAX_BYTES:
        raise ValueError(f"plan exceeds {MAX_BYTES} bytes")
    return json.loads(raw.decode("utf-8"), object_pairs_hook=object_pairs)


def check_fields(data, fields, label):
    if not isinstance(data, dict):
        raise ValueError(f"{label} must be an object")
    missing, extra = fields - data.keys(), data.keys() - fields
    if missing:
        raise ValueError(f"{label}: missing {', '.join(sorted(missing))}")
    if extra:
        raise ValueError(f"{label}: unknown {', '.join(sorted(extra))}")


def label_text(value, label):
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError(f"{label} must be a nonempty single line of text")
    return value.strip()


def labels(values, label, *, empty=True, unique=True):
    if not isinstance(values, list) or (not empty and not values):
        raise ValueError(f"{label} must be {'a' if empty else 'a nonempty'} list")
    result = tuple(label_text(value, label) for value in values)
    if unique and len(set(result)) != len(result):
        raise ValueError(f"{label} contains duplicate entries")
    return result


def instant(value, label):
    value = label_text(value, label)
    if not STAMP.fullmatch(value) or value.endswith("-00:00"):
        raise ValueError(f"{label} must be an ISO timestamp with an explicit UTC offset")
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00")).astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise ValueError(f"{label} is not a valid UTC-normalizable timestamp") from None


def utc_string(stamp):
    return stamp.isoformat(timespec="seconds").replace("+00:00", "Z")


def parse_changes(plan):
    check_fields(plan, {"changes"}, "plan")
    rows = plan["changes"]
    if not isinstance(rows, list) or not 1 <= len(rows) <= MAX_CHANGES:
        raise ValueError(f"changes must contain 1–{MAX_CHANGES} entries")
    items = {}
    for n, row in enumerate(rows, 1):
        where = f"change {n}"
        check_fields(row, FIELDS, where)
        key = label_text(row["id"], where + " id")
        if key in items:
            raise ValueError(f"duplicate change id: {key}")
        start, end = (instant(row[name], f"{key} {name}") for name in ("start", "end"))
        if end <= start:
            raise ValueError(f"{key}: end must be later than start")
        rb = row["rollback"]
        check_fields(rb, {"trigger", "steps", "minutes"}, f"{key} rollback")
        minutes = rb["minutes"]
        if type(minutes) is not int or not 1 <= minutes <= 1440:
            raise ValueError(f"{key}: rollback minutes must be an integer between 1 and 1440")
        assets = labels(row["assets"], f"{key} assets", empty=False)
        normalized = {asset.casefold() for asset in assets}
        if len(normalized) != len(assets):
            raise ValueError(f"{key}: duplicate asset IDs (case insensitive)")
        if "*" in normalized and len(normalized) > 1:
            raise ValueError(f"{key}: use '*' alone to mark site-wide impact")
        items[key] = Change(
            key, label_text(row["title"], f"{key} title"),
            label_text(row["approval_ref"], f"{key} approval_ref"),
            label_text(row["owner"], f"{key} owner"), tuple(sorted(normalized)),
            label_text(row["impact"], f"{key} impact"), start, end,
            label_text(rb["trigger"], f"{key} rollback trigger"),
            labels(rb["steps"], f"{key} rollback steps", empty=False, unique=False),
            minutes, labels(row["depends_on"], f"{key} depends_on"),
        )
    for change in items.values():
        for dep in change.depends_on:
            if dep == change.id:
                raise ValueError(f"{change.id}: cannot depend on itself")
            if dep not in items:
                raise ValueError(f"{change.id}: unknown dependency {dep}")
    return items


def cycles(items):
    active, done, found = [], set(), []

    def visit(key):
        if key in active:
            found.append(" -> ".join(active[active.index(key):] + [key]))
            return
        if key in done:
            return
        active.append(key)
        for dep in sorted(items[key].depends_on):
            visit(dep)
        active.pop()
        done.add(key)

    for key in sorted(items):
        visit(key)
    return found


def assess(items):
    ordered = sorted(items.values(), key=lambda c: (c.start, c.id))
    findings = [f"Dependency cycle: {cycle}" for cycle in cycles(items)]
    for c in ordered:
        if timedelta(minutes=c.rollback_minutes) >= c.end - c.start:
            findings.append(f"{c.id}: rollback must leave time for change work")
        for dep in sorted(c.depends_on):
            if items[dep].end > c.start:
                findings.append(f"{c.id}: dependency {dep} ends after it starts")
    for a, b in combinations(ordered, 2):
        if b.start >= a.end:
            continue
        shared = set(a.assets) & set(b.assets)
        if "*" in a.assets or "*" in b.assets:
            findings.append(f"{a.id} / {b.id}: overlapping windows (site-wide impact)")
        elif shared:
            findings.append(f"{a.id} / {b.id}: overlapping windows on {', '.join(sorted(shared))}")
    return ordered, findings


def make_report(items):
    ordered, findings = assess(items)
    rows = []
    for c in ordered:
        duration = timedelta(minutes=c.rollback_minutes)
        deadline = c.end - duration if duration < c.end - c.start else None
        rows.append({
            "id": c.id, "title": c.title, "owner": c.owner,
            "approval_ref": c.approval_ref, "assets": list(c.assets), "impact": c.impact,
            "start_utc": utc_string(c.start), "end_utc": utc_string(c.end),
            "latest_rollback_start_utc": utc_string(deadline) if deadline else None,
            "rollback": {"minutes": c.rollback_minutes, "trigger": c.trigger, "steps": list(c.steps)},
            "depends_on": list(c.depends_on),
        })
    return {"ready": not findings, "findings": findings, "changes": rows}


def render(report):
    print("Ready for human review." if report["ready"] else "Conflicts found; revise the plan.")
    for row in report["changes"]:
        print(f'{row["id"]} — {row["title"]} ({row["owner"]}; {row["approval_ref"]})')
        print(f'  {row["start_utc"]} to {row["end_utc"]}: {", ".join(row["assets"])}')
        print(f'  Impact: {row["impact"]}')
        print(f'  Dependencies: {", ".join(row["depends_on"]) or "none"}')
        rb = row["rollback"]
        print(f'  Rollback: {rb["trigger"]} ({rb["minutes"]} min)')
        print(f'  Latest rollback start: {row["latest_rollback_start_utc"] or "does not fit"}')
        for number, step in enumerate(rb["steps"], 1):
            print(f"    {number}. {step}")
    for finding in report["findings"]:
        print(f"! {finding}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="local JSON change plan")
    parser.add_argument("--json", action="store_true", help="emit machine-readable findings")
    args = parser.parse_args()
    try:
        report = make_report(parse_changes(read_plan(args.plan)))
    except (OSError, ValueError, RecursionError) as exc:
        print(f"Invalid plan: {exc}", file=sys.stderr)
        return 2
    if args.json:
        print(json.dumps(report, indent=2))
    else:
        render(report)
    return 0 if report["ready"] else 1


if __name__ == "__main__":
    sys.exit(main())
