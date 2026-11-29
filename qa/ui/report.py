"""Join Playwright JSON results to the UI interaction catalog and print honest counts.

Usage:
  python qa/ui/report.py --json out/ui-preview.json out/ui-staging.json --env "<label>" --sha <sha> \
      --out reports/ui [--defects qa/ui/DEFECTS.md]

Rules (from the QA spec): failed, skipped, blocked, flaky and missing mandatory cases are never passes.
A case that ran at reduced duration is reported as `passed-reduced`, not `passed`.
Planned count (catalog size) is reported separately from executed count.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

CATALOG = Path(__file__).with_name("TEST_CASE_CATALOG.csv")
ID_RE = re.compile(r"^(UI-\d{4})\b")
RANK = {"failed": 0, "flaky": 1, "blocked": 2, "not-run": 3, "skipped": 3, "passed-reduced": 4, "not-applicable": 5, "passed": 6}


def load_catalog() -> list[dict[str, str]]:
    with CATALOG.open(encoding="utf-8", newline="") as f:
        return list(csv.DictReader(f))


def classify(test: dict) -> tuple[str, str]:
    results = test.get("results") or []
    last = results[-1] if results else {}
    annotations = {a.get("type"): a.get("description", "") for a in test.get("annotations", [])}
    status = test.get("status")
    if status == "skipped" or last.get("status") == "skipped":
        if "blocked" in annotations:
            return "blocked", annotations["blocked"]
        if "na" in annotations:
            return "not-applicable", annotations["na"]
        return "skipped", ""
    if status == "flaky":
        return "flaky", "passed only after retry"
    if status == "expected" and last.get("status") == "passed":
        return ("passed-reduced", annotations.get("reduced", "")) if "reduced" in annotations else ("passed", "")
    err = (last.get("error") or {}).get("message") or ""
    return "failed", re.sub(r"\x1b\[[0-9;]*m", "", err).strip().splitlines()[0][:300] if err else status or "failed"


def walk(suite: dict, file: str | None = None):
    file = suite.get("file") or file
    for spec in suite.get("specs", []):
        for t in spec.get("tests", []):
            yield spec, t, spec.get("file") or file
    for child in suite.get("suites", []):
        yield from walk(child, file)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", nargs="+", required=True)
    ap.add_argument("--env", default="unspecified")
    ap.add_argument("--sha", default="unknown")
    ap.add_argument("--out", default="reports/ui")
    ap.add_argument("--run-url", default="")
    ap.add_argument("--defects", default="")
    ap.add_argument("--latest-wins", action="store_true", help="results files are chronological reruns: a later file replaces earlier results for the same case id")
    a = ap.parse_args()

    catalog = load_catalog()
    by_id = {c["ID"]: c for c in catalog}
    runs: dict[str, list[dict]] = defaultdict(list)
    unmapped: list[str] = []
    for path in a.json:
        if a.latest_wins:
            seen_now = set()
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        for spec, t, file in walk({"suites": data.get("suites", [])}):
            m = ID_RE.match(spec["title"])
            if not m or m.group(1) not in by_id:
                unmapped.append(spec["title"])
                continue
            status, detail = classify(t)
            if a.latest_wins and m.group(1) not in seen_now:
                seen_now.add(m.group(1))
                runs[m.group(1)] = []
            runs[m.group(1)].append({"project": t.get("projectName", "?"), "status": status, "detail": detail, "file": Path(file or "").name,
                                      "duration": (t.get("results") or [{}])[-1].get("duration", 0), "source": Path(path).stem})

    rollup: dict[str, tuple[str, str]] = {}
    for c in catalog:
        rs = runs.get(c["ID"], [])
        if not rs:
            rollup[c["ID"]] = ("not-run", "no result recorded")
            continue
        executed = [r for r in rs if r["status"] in ("passed", "passed-reduced", "failed", "flaky")]
        if any(r["status"] == "failed" for r in rs):
            f = next(r for r in rs if r["status"] == "failed")
            rollup[c["ID"]] = ("failed", f"[{f['project']}] {f['detail']}")
        elif any(r["status"] == "flaky" for r in rs):
            rollup[c["ID"]] = ("flaky", "")
        elif executed and all(r["status"] == "passed" for r in executed):
            rollup[c["ID"]] = ("passed", "")
        elif executed:
            rollup[c["ID"]] = ("passed-reduced", "reduced duration")
        else:
            best = max(rs, key=lambda r: RANK[r["status"]])
            rollup[c["ID"]] = (best["status"], best["detail"])

    totals = Counter(s for s, _ in rollup.values())
    per_exec = Counter(r["status"] for rs in runs.values() for r in rs)
    executed_n = sum(totals[s] for s in ("passed", "passed-reduced", "failed", "flaky"))
    p0 = [c for c in catalog if c["Priority"] == "P0"]
    p0_bad = [c["ID"] for c in p0 if rollup[c["ID"]][0] not in ("passed", "not-applicable")]
    fin = [f"UI-{n:04d}" for n in range(268, 285)] + ["UI-0234", "UI-0277"]
    fin_bad = [i for i in fin if rollup[i][0] not in ("passed", "not-applicable")]
    app_errors = [i for i, (s, d) in rollup.items() if s == "failed" and re.search(r"pageerror|console\.error|unexpected page errors", d)]
    defects_text = Path(a.defects).read_text(encoding="utf-8") if a.defects and Path(a.defects).exists() else ""
    open_ch = len(re.findall(r"\|\s*(critical|high)\s*\|\s*open\s*\|", defects_text, re.I))

    gates = [
        ("All applicable P0 cases pass", not p0_bad, f"{len(p0) - len(p0_bad)}/{len(p0)} P0 cases pass or are not applicable; open: {', '.join(p0_bad[:40])}{' ...' if len(p0_bad) > 40 else ''}"),
        ("No unresolved critical/high defects", open_ch == 0, f"{open_ch} open critical/high defects in {a.defects or 'no defects file'}"),
        ("No duplicate or unauthorized financial mutation", not fin_bad, "financial cases (UI-0268..0284, UI-0234, UI-0277) not passing: " + (", ".join(fin_bad) or "none")),
        ("No uncaught application errors", not app_errors, "failing cases with uncaught page/console errors: " + (", ".join(app_errors) or "none")),
        ("No missing mandatory case", totals["not-run"] == 0, f"{totals['not-run']} catalog cases have no result"),
    ]

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    cat_rows = defaultdict(Counter)
    for c in catalog:
        cat_rows[c["Category"]][rollup[c["ID"]][0]] += 1
    report = {"env": a.env, "sha": a.sha, "run_url": a.run_url, "planned": len(catalog), "executed": executed_n, "rollup_counts": dict(totals),
              "executions_by_status": dict(per_exec), "gates": [{"gate": g, "met": m, "detail": d} for g, m, d in gates], "unmapped_tests": unmapped,
              "cases": {i: {"status": s, "detail": d, "runs": runs.get(i, [])} for i, (s, d) in rollup.items()}}
    (out / "ui-report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
    with (out / "traceability.csv").open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["ID", "Category", "Priority", "Status", "Profiles", "Spec files", "Detail"])
        for c in catalog:
            rs = runs.get(c["ID"], [])
            w.writerow([c["ID"], c["Category"], c["Priority"], rollup[c["ID"]][0], ";".join(sorted({r["project"] for r in rs})),
                        ";".join(sorted({r["file"] for r in rs})), rollup[c["ID"]][1]])

    lines = [f"# FinShot UI interaction QA: {a.env}", "", f"Commit `{a.sha}`" + (f" · [run]({a.run_url})" if a.run_url else ""), "",
             f"**Planned {len(catalog)} · executed {executed_n}** (passed {totals['passed']}, passed at reduced duration {totals['passed-reduced']}, "
             f"failed {totals['failed']}, flaky {totals['flaky']}) · blocked {totals['blocked']} · not applicable {totals['not-applicable']} · "
             f"skipped {totals['skipped']} · not run {totals['not-run']}", "",
             "Blocked, not-applicable, skipped, reduced-duration and not-run cases are not passes.", "",
             "## Release gates", "", "| Gate | Status | Evidence |", "|---|---|---|"]
    lines += [f"| {g} | {'MET' if m else 'NOT MET'} | {d} |" for g, m, d in gates]
    lines += ["", "## By category", "", "| Category | passed | reduced | failed | flaky | blocked | n/a | not run |", "|---|---|---|---|---|---|---|---|"]
    for cat, cnt in cat_rows.items():
        lines.append(f"| {cat} | {cnt['passed']} | {cnt['passed-reduced']} | {cnt['failed']} | {cnt['flaky']} | {cnt['blocked']} | {cnt['not-applicable']} | {cnt['not-run'] + cnt['skipped']} |")
    lines += ["", f"Executions across profiles: {dict(per_exec)}", ""]
    for title, st in (("Failed", "failed"), ("Flaky", "flaky"), ("Blocked", "blocked"), ("Not applicable", "not-applicable")):
        rows = [(i, d) for i, (s, d) in rollup.items() if s == st]
        if rows:
            lines += [f"## {title} ({len(rows)})", ""] + [f"- **{i}** {by_id[i]['Steps / stimulus'][:80]} — {d[:240]}" for i, d in rows] + [""]
    if unmapped:
        lines += ["## Tests without a catalog id", ""] + [f"- {t}" for t in unmapped] + [""]
    (out / "ui-summary.md").write_text("\n".join(lines), encoding="utf-8")
    print("\n".join(lines[:12]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
