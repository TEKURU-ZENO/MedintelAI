"""
Does field-level review routing catch the wrong values? Scores the evidence layer on the gold pages with
labelled fields (prescriptions: patient name, age, sex, date; each medicine's drug, strength, timing...).

Each predicted field the gold page labels is marked correct or wrong against the gold value, and its
verification_status says whether it was routed to review. The numbers that matter:
  silent_error_rate   wrong fields that passed every check / all wrong fields   (want 0: a wrong dose that
                      nobody is asked to look at)
  auto_pass_accuracy  correct fields among those that passed / passed fields    (how far "ready" can be trusted)
  review_load         fields routed to review / all fields                      (reviewer effort)
  suggestion_hit      wrong fields whose normalized_value or alternatives hold the gold value

The pipeline runs once per page and its output is cached (outputs/evidence_eval/cache), so thresholds can be
re-tuned without the GPU:  python scripts/evaluate_evidence.py --cached --critical-conf 0.85

With --rank the local vision-language check (app/ai/ocr/field_ranker.py) also runs on every critical field.
Its rankings are cached per model (outputs/evidence_eval/cache/rank_<model>), so --agree-p / --disagree-p can
be re-tuned without the GPU.

Usage (from backend/):
    python scripts/evaluate_evidence.py            # run the pipeline on every labelled page, then score
    python scripts/evaluate_evidence.py --cached   # score the cached outputs
    python scripts/evaluate_evidence.py --cached --rank Qwen/Qwen3-VL-8B-Instruct
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parent.parent
REPO = BACKEND.parent
sys.path.insert(0, str(BACKEND))
sys.path.insert(0, str(BACKEND / "scripts"))

from evaluate_gold import GOLD_DIR, MED_ATTRS, _fval  # noqa: E402

OUT_DIR = REPO / "outputs" / "evidence_eval"
CACHE = OUT_DIR / "cache"
PATIENT = ("patient_name", "age", "sex", "date")


def labelled_pages():
    for p in sorted(GOLD_DIR.glob("*.json")):
        gold = json.loads(p.read_text(encoding="utf-8"))
        f = gold.get("fields") or {}
        if f.get("medications") or any(f.get(k) for k in PATIENT):
            yield p, gold


def run_pages(pages, cache):
    os.chdir(BACKEND)
    from app.ai.pipeline.pipeline_controller import PipelineController
    controller = PipelineController()
    cache.mkdir(parents=True, exist_ok=True)
    make_reader = controller._second_reader
    for path, gold in pages:
        img = path.parent / gold["image"]
        second = {}

        def recording(images, _make=make_reader, _store=second):
            read = _make(images)
            if read is None:
                return None
            def wrapped(block):
                _store[block.get("id")] = text = read(block)
                return text
            return wrapped
        controller._second_reader = recording
        result = controller.process_document(img.read_bytes(), doc_name=img.name)
        keep = {k: result.get(k) for k in ("blocks", "structured", "unread_lines", "review_summary")}
        keep["second_reads"] = second
        (cache / f"{path.stem}.json").write_text(json.dumps(keep, default=str), encoding="utf-8")
        print(f"read {path.stem}", flush=True)


def rank_fields(page_stem, gold, fields, model, params, cache=None, correct=False):
    """Runs (or replays from cache) the vision-language check on the page's critical fields."""
    import cv2
    from app.ai.ocr.field_ranker import FieldRanker, line_crop
    store = (cache or CACHE) / ("rank_" + model.replace("/", "_"))
    store.mkdir(parents=True, exist_ok=True)
    path = store / f"{page_stem}.json"
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    if saved is None:
        global _READER
        if _READER is None:
            from app.ai.ocr.vlm_reader import VLMLineReader
            _READER = VLMLineReader(model=model, device="cuda")
        image = cv2.imread(str(GOLD_DIR / gold["image"]))
        recorder = FieldRanker(_READER, params)
        probe = json.loads(json.dumps(fields))  # recorded on a copy; the replay below decides with this run's mode
        recorder.check(probe, lambda f: line_crop(image, f.get("source_bbox")))
        saved = {f["id"]: {k: f["ai_check"][k] for k in ("answer", "candidates")} for f in probe if f.get("ai_check")}
        path.write_text(json.dumps(saved), encoding="utf-8")
    ranker = FieldRanker(None, params, correct=correct)
    for f in fields:
        if f["id"] in saved and ranker.wants_check(f):
            ranker.apply(f, saved[f["id"]]["candidates"], saved[f["id"]]["answer"])


_READER = None


def _similar(a: str, b: str) -> float:
    from difflib import SequenceMatcher
    return SequenceMatcher(None, a, b).ratio()


def score_page(gold_fields, fields):
    """(field_id, attribute, correct, routed, suggestion_hit) for each predicted field the gold labels."""
    rows = []
    labelled = {a for m in gold_fields.get("medications", []) for a in MED_ATTRS if m.get(a)}
    for f in fields:
        if f["category"] == "patient" and f["field_name"] in PATIENT and gold_fields.get(f["field_name"]):
            gold = _fval(gold_fields[f["field_name"]])
            rows.append(_row(f, gold))
    # Medicines: each predicted medicine is paired with the gold medicine whose drug name is closest
    groups = {}
    for f in fields:
        if f["category"] == "medication":
            groups.setdefault(f["group"], {})[f["field_name"]] = f
    gold_meds = list(gold_fields.get("medications", []))
    used = set()
    for group, attrs in groups.items():
        drug = attrs.get("drug")
        if drug is None:
            continue
        best, best_s = None, 0.0
        for i, g in enumerate(gold_meds):
            s = _similar(_fval(drug["value"]), _fval(g.get("drug", "")))
            if i not in used and s > best_s:
                best, best_s = i, s
        gold_med = gold_meds[best] if best is not None and best_s >= 0.5 else None
        if gold_med is not None:
            used.add(best)
        for name in {"drug"} | labelled:
            f = attrs.get(name) or (attrs.get("instructions") if name == "timing" else None)
            if f is None:
                continue
            gold = _fval(gold_med.get(name, "")) if gold_med else None
            rows.append(_row(f, gold))
    missed = sum(1 for k in PATIENT if gold_fields.get(k)) + sum(1 + len([a for a in labelled if m.get(a)])
                                                               for m in gold_meds)
    missed -= sum(1 for r in rows if r["correct"])
    return rows, max(0, missed)


def _row(f, gold):
    correct = gold is not None and _fval(f["value"]) == gold
    options = [f.get("normalized_value"), f.get("raw_value")] + list(f.get("alternatives") or [])
    hit = (not correct) and gold is not None and any(o and _fval(o) == gold for o in options)
    return {"id": f["id"], "field": f["field_name"], "value": f["value"], "gold": gold, "correct": correct,
            "routed": f["verification_status"] == "needs_review", "suggestion_hit": hit,
            "confidence": f["recognition_confidence"], "reasons": f["review_reasons"],
            "ai": (f.get("ai_check") or {}).get("verdict"),
            "ai_original": (f.get("ai_check") or {}).get("original"),
            "was_correct": gold is not None and _fval((f.get("ai_check") or {}).get("original") or f["value"]) == gold}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--cached", action="store_true", help="score cached pipeline outputs (no GPU)")
    ap.add_argument("--critical-conf", type=float, default=None)
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--rank", default=None, help="vision-language model id for the field check")
    ap.add_argument("--agree-p", type=float, default=None)
    ap.add_argument("--disagree-p", type=float, default=None)
    ap.add_argument("--correct", action="store_true", help="correct-then-flag: the AI's reading replaces the value")
    ap.add_argument("--label", default=None, help="separate cache for this run (e.g. a run with HTR_AI_CORRECT=1)")
    args = ap.parse_args()

    pages = list(labelled_pages())
    cache = CACHE if not args.label else OUT_DIR / f"cache_{args.label}"
    if not args.cached:
        run_pages(pages, cache)
    from app.ai.ocr.field_evidence import CRITICAL_CONF, EvidenceBuilder
    builder = EvidenceBuilder(critical_conf=args.critical_conf if args.critical_conf is not None else CRITICAL_CONF)
    params = {k: v for k, v in (("agree_p", args.agree_p), ("disagree_p", args.disagree_p)) if v is not None}
    rows, missed = [], 0
    for path, gold in pages:
        cached = cache / f"{path.stem}.json"
        if not cached.exists():
            print(f"no cached output for {path.stem}; run without --cached")
            continue
        out = json.loads(cached.read_text(encoding="utf-8"))
        seconds = out.get("second_reads") or {}
        fields = builder.build(out["blocks"] or [], out["structured"],
                               second_read=(lambda b, _s=seconds: _s.get(b.get("id"))) if seconds else None)
        if args.rank:
            rank_fields(path.stem, gold, fields, args.rank, params, cache, args.correct)
        page_rows, page_missed = score_page(gold["fields"], fields)
        for r in page_rows:
            r["page"] = path.stem
        rows += page_rows
        missed += page_missed

    wrong = [r for r in rows if not r["correct"]]
    passed = [r for r in rows if not r["routed"]]
    report = {
        "critical_conf": builder.critical_conf,
        "rank_model": args.rank,
        "label": args.label,
        "correct_mode": args.correct,
        "ai_corrected_fields": sum(bool(r["ai_original"]) for r in rows),
        "ai_fixed": sum(bool(r["ai_original"]) and r["correct"] and not r["was_correct"] for r in rows),
        "ai_broke": sum(bool(r["ai_original"]) and r["was_correct"] and not r["correct"] for r in rows),
        "ai_changed_wrong_to_wrong": sum(bool(r["ai_original"]) and not r["was_correct"] and not r["correct"] for r in rows),
        "word_corrected_fields": sum(any("Local AI corrected" in x and "%)" not in x for x in r["reasons"]) for r in rows),
        "ai_verdicts": {v: sum(r["ai"] == v for r in rows) for v in ("agrees", "disagrees", "unsure")} if args.rank else None,
        "fields_scored": len(rows),
        "gold_fields_not_extracted": missed,
        "wrong": len(wrong),
        "wrong_routed": sum(r["routed"] for r in wrong),
        "silent_errors": sum(not r["routed"] for r in wrong),
        "silent_error_rate": round(sum(not r["routed"] for r in wrong) / max(1, len(wrong)), 4),
        "auto_pass_accuracy": round(sum(r["correct"] for r in passed) / max(1, len(passed)), 4),
        "review_load": round(sum(r["routed"] for r in rows) / max(1, len(rows)), 4),
        "suggestion_hit": round(sum(r["suggestion_hit"] for r in wrong) / max(1, len(wrong)), 4),
        "silent": [{k: r[k] for k in ("page", "id", "value", "gold", "confidence")} for r in wrong if not r["routed"]],
    }
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    (OUT_DIR / f"report{'_' + args.label if args.label else ''}{'_correct' if args.correct else ''}.json").write_text(json.dumps({"summary": report, "rows": rows}, indent=1), encoding="utf-8")
    for k, v in report.items():
        if k != "silent":
            print(f"{k:28s} {v}")
    if report["silent"]:
        print("\nWrong fields that passed every check:")
        for s in report["silent"]:
            print(f"  {s['page']:32s} {s['id']:28s} read {s['value']!r:24s} gold {s['gold']!r}  conf {s['confidence']}")
    if args.verbose:
        for r in rows:
            mark = "ok " if r["correct"] else "BAD"
            print(f"{mark} {'review' if r['routed'] else 'pass  '} {str(r['ai']):9s} {r['page']:32s} {r['id']:26s} {r['value']!r} / {r['gold']!r}")


if __name__ == "__main__":
    main()
