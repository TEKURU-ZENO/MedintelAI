"""
Gold regression gate: fails when a change makes any gold page or group worse than the saved baseline.

    python scripts/evaluate_gold.py --label current          # read every gold page
    python scripts/check_regression.py current               # compare outputs/gold_eval/current.json
    python scripts/check_regression.py current --update      # accept it as the new baseline

The baseline (datasets/gold_baseline.json) keeps per-page line CER, word F1 and field F1 plus the
group averages. Tolerances allow run-to-run noise (GPU kernels are not bit-exact) but no real step back:
  page   line CER may rise by at most PAGE_CER_TOL, word F1 / field F1 may fall by at most PAGE_F1_TOL
  group  average line CER may rise by at most GROUP_CER_TOL, field F1 may fall by at most GROUP_F1_TOL
Exit code 1 lists every regression, so it can gate a merge or a model swap.
"""
import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent.parent
BASELINE = REPO / "datasets" / "gold_baseline.json"
REPORTS = REPO / "outputs" / "gold_eval"

PAGE_CER_TOL = 0.03
PAGE_F1_TOL = 0.03
GROUP_CER_TOL = 0.005
GROUP_F1_TOL = 0.005
KEEP = ("line_cer", "line_wer", "word_f1", "field_f1", "order_tau")


def slim(report):
    return {"summary": {g: {k: s.get(k) for k in ("pages",) + KEEP} for g, s in report["summary"].items()},
            "pages": {p["page"]: {k: p.get(k) for k in KEEP} for p in report["pages"]}}


def compare(base, cur):
    problems = []
    for page, b in base["pages"].items():
        c = cur["pages"].get(page)
        if c is None:
            continue  # a partial run (--only) checks only the pages it read
        if c["line_cer"] is not None and b["line_cer"] is not None and c["line_cer"] > b["line_cer"] + PAGE_CER_TOL:
            problems.append(f"{page}: line CER {b['line_cer']:.3f} -> {c['line_cer']:.3f}")
        for k in ("word_f1", "field_f1"):
            if c.get(k) is not None and b.get(k) is not None and c[k] < b[k] - PAGE_F1_TOL:
                problems.append(f"{page}: {k} {b[k]:.3f} -> {c[k]:.3f}")
    partial = set(cur["pages"]) != set(base["pages"])
    if not partial:
        for g, b in base["summary"].items():
            c = cur["summary"].get(g)
            if c is None:
                problems.append(f"group {g} missing")
                continue
            if c["line_cer"] > b["line_cer"] + GROUP_CER_TOL:
                problems.append(f"group {g}: line CER {b['line_cer']:.4f} -> {c['line_cer']:.4f}")
            if b.get("field_f1") is not None and c.get("field_f1") is not None and c["field_f1"] < b["field_f1"] - GROUP_F1_TOL:
                problems.append(f"group {g}: field F1 {b['field_f1']:.4f} -> {c['field_f1']:.4f}")
    return problems


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("label", help="report name in outputs/gold_eval (without .json)")
    ap.add_argument("--update", action="store_true", help="save this report as the new baseline")
    args = ap.parse_args()
    cur = slim(json.loads((REPORTS / f"{args.label}.json").read_text(encoding="utf-8")))
    if args.update or not BASELINE.exists():
        BASELINE.write_text(json.dumps(cur, indent=1), encoding="utf-8")
        print(f"baseline saved from {args.label} ({len(cur['pages'])} pages)")
        return 0
    base = json.loads(BASELINE.read_text(encoding="utf-8"))
    problems = compare(base, cur)
    better = sum(1 for p, b in base["pages"].items() if p in cur["pages"]
                 and cur["pages"][p]["line_cer"] is not None and b["line_cer"] is not None
                 and cur["pages"][p]["line_cer"] < b["line_cer"] - PAGE_CER_TOL)
    print(f"{len(cur['pages'])} pages checked, {better} clearly better, {len(problems)} regression(s)")
    for p in problems:
        print("  REGRESSION", p)
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
