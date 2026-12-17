"""
Field-level evidence over structured extraction: every fact the HIS might store, with where it came from and
whether an automated check stands behind it.

Each field keeps three values apart, so a terminology guess never silently replaces what was written:
  raw_value         what the recogniser read (automatic spelling corrections undone)
  normalized_value  what correction / terminology / format normalisation proposes (None when it agrees)
  confirmed_value   what a reviewer approved (None until then; set by the client, never by the engine)

and its evidence: page, box (pixels and normalised), source blocks and their text, engine, line confidence,
other readings, validation issues. `verification_status` is
  needs_review  an automated check failed (low confidence, auto-correction, recogniser disagreement,
                approximate drug match, implausible value, dose read far from its medicine...)
  unverified    every check passed, but nobody has confirmed it
  confirmed     a reviewer approved it (client side)

`document_reliability` replaces "mean block confidence" as the page verdict: it reports OCR confidence,
the share of critical fields that need review and the unread lines separately, so a page with confident
characters and a doubtful dose is not reported as reliable.
"""
import re
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

# Fields where a wrong value can harm a patient: identity, medication dosing, lab values, allergies
CRITICAL = {
    "patient": {"patient_name", "age", "sex", "date"},
    "medication": {"drug", "strength", "frequency", "duration", "route", "concentration"},
    "lab_result": {"test", "value", "unit", "reference_range"},
}
MED_FIELDS = ("drug", "strength", "frequency", "duration", "timing", "instructions", "route", "concentration",
              "preparation")
LAB_FIELDS = ("test", "value", "unit", "reference_range", "flag")
PATIENT_FIELDS = ("patient_name", "age", "sex", "date", "doctor", "weight")
ALLERGY_KEY = re.compile(r"allerg", re.IGNORECASE)
# Words beside a patient field on its line: the field is looked for on those lines first
PATIENT_HINTS = {
    "patient_name": r"name|patient|\bpt\b|mr\.|mrs\.|ms\.", "age": r"\bage\b|yrs|years|\by\s*/", "sex": r"sex|gender|m\s*/\s*f",
    "date": r"date|\bdt\b", "doctor": r"\bdr\b|doctor|consultant", "weight": r"\bwt\b|weight|kg",
}

# A critical field on a line read below this confidence goes to review. Printed lines read at 0.9+;
# handwriting the ensemble agrees on reads around 0.8. Fitted on the labelled prescriptions (see
# backend/scripts/evaluate_evidence.py): the point where wrong fields stop passing unflagged.
CRITICAL_CONF = 0.80
FIELD_CONF = 0.60          # any field below this goes to review
FAR_ROWS = 2               # a dose read more than this many lines below its medicine may belong to another one

_WORD = re.compile(r"[A-Za-z0-9]+(?:[.'/-][A-Za-z0-9]+)*")


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def _union(boxes: Iterable[List[float]]) -> Optional[List[float]]:
    boxes = [b for b in boxes if b and len(b) >= 4]
    if not boxes:
        return None
    return [min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)]


def _revert(value: str, blocks: List[Dict[str, Any]]) -> str:
    """The value as the recogniser read it: automatic corrections on its source lines undone, word by word."""
    raw = value
    for b in blocks:
        for c in b.get("corrections") or []:
            to, frm = c.get("to"), c.get("from")
            if to and frm is not None and to != frm:
                raw = re.sub(rf"(?<![A-Za-z0-9]){re.escape(to)}(?![A-Za-z0-9])", frm, raw, flags=re.IGNORECASE)
    return raw


def _locate(value: str, blocks: List[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], Optional[Tuple[int, int]]]:
    """The source block holding a value, and the value's character span in that block's text when found."""
    if not blocks:
        return None, None
    if not value:
        return blocks[0], None
    # A whole-token match first: age "12" is not the "12" inside "2024-12-16"
    token = re.compile(rf"(?<![A-Za-z0-9-]){re.escape(value)}(?![A-Za-z0-9-])", re.IGNORECASE)
    for b in blocks:
        m = token.search(b.get("text") or "")
        if m:
            return b, (m.start(), m.end())
    for b in blocks:
        at = (b.get("text") or "").lower().find(value.lower())
        if at >= 0:
            return b, (at, at + len(value))
    target = _compact(value)
    if target:
        for b in blocks:
            if target in _compact(b.get("text") or ""):
                return b, None
    # Normalised values ("5 days" from "x5d", "1-0-1" from "1 - 0 - 1"): the block sharing the most digits / words
    tokens = set(_compact(t) for t in _WORD.findall(value)) - {""}
    best, score = None, 0
    for b in blocks:
        words = set(_compact(t) for t in _WORD.findall(b.get("text") or ""))
        s = len(tokens & words)
        if s > score:
            best, score = b, s
    return best or blocks[0], None


def _other_readings(block: Dict[str, Any], second: Optional[str] = None) -> List[str]:
    """What the other recogniser(s) read on this line (the ensemble's losing readings, or an on-demand second read)."""
    shown = {_compact(block.get("text")), _compact(block.get("raw_text"))}
    out = [t for t in (block.get("readings") or {}).values() if t and _compact(t) not in shown]
    if second and _compact(second) not in shown:
        out.append(second)
    return out


def _closest_span(value: str, other: str) -> Optional[str]:
    """The run of words in another reading that best matches the value ("10 mg" for "70mg")."""
    from difflib import SequenceMatcher
    words = other.split()
    target = _compact(value)
    n = max(1, len(value.split()))
    cands = []
    for size in (n - 1, n, n + 1):
        for i in range(0, max(1, len(words) - size + 1)) if size >= 1 else ():
            cand = " ".join(words[i:i + size]).strip(" ,.;:")
            cands.append((SequenceMatcher(None, target, _compact(cand)).ratio(), cand))
    if not cands:
        return None
    top = max(r for r, _ in cands)
    if top < 0.5:
        return None
    # Among near-best matches, the one as long as the value ("10 mg" over "mg", "Wei Li" over "Wei")
    close = [(abs(len(_compact(c)) - len(target)), -r, c) for r, c in cands if r >= max(0.5, top - 0.2)]
    return min(close)[2]


def _plausible(name: str, other: str) -> bool:
    """Whether another reading could be this field at all; an impossible one ("2024-12-76") is the weaker reader's noise."""
    if name == "date":
        nums = [int(n) for n in re.findall(r"\d+", other)]
        if len(nums) < 3:
            return False
        y, a, b = (nums[0], nums[1], nums[2]) if nums[0] > 31 else (nums[2], nums[1], nums[0])
        return 1 <= a <= 12 and 1 <= b <= 31 or (1 <= b <= 12 and 1 <= a <= 31)
    if name == "age":
        m = re.search(r"\d+", other)
        return bool(m) and 0 < int(m.group()) <= 120
    if name in ("strength", "value", "concentration", "frequency", "duration"):
        return bool(re.search(r"\d", other))
    return True


def _flags_for(block: Dict[str, Any], span: Optional[Tuple[int, int]], value: str) -> List[Dict[str, Any]]:
    """The block's word flags that fall on this value (by span, else by word)."""
    out = []
    words = {w.lower() for w in _WORD.findall(value or "")}
    for f in block.get("review") or []:
        if span is not None and f.get("start") is not None:
            if f["start"] < span[1] and f.get("end", f["start"]) > span[0]:
                out.append(f)
        elif (f.get("word") or "").lower() in words:
            out.append(f)
    return out


class EvidenceBuilder:
    def __init__(self, critical_conf: float = CRITICAL_CONF, field_conf: float = FIELD_CONF):
        self.critical_conf = critical_conf
        self.field_conf = field_conf
        self._second_read = None
        self._second_cache: Dict[Any, Optional[str]] = {}

    # ------------------------------------------------------------------
    def build(self, blocks: List[Dict[str, Any]], structured: Optional[Dict[str, Any]],
              second_read: Optional[Callable[[Dict[str, Any]], Optional[str]]] = None) -> List[Dict[str, Any]]:
        """
        `second_read(block)` reads a line with the other recogniser; it is asked only for critical fields on
        lines one recogniser read alone, so a confident misread ("70 mg" for "10 mg") still meets a second opinion.
        """
        if not structured:
            return []
        self._second_read = second_read
        self._second_cache: Dict[Any, Optional[str]] = {}
        by_id = {b.get("id"): b for b in blocks if b.get("id") is not None}
        body = sorted((b for b in blocks if (b.get("text") or "").strip() and b.get("role") != "signature"),
                      key=lambda b: (b.get("page", 1), b.get("reading_order", 0)))
        row_of = {id(b): i for i, b in enumerate(body)}
        fields: List[Dict[str, Any]] = []

        for name in PATIENT_FIELDS:
            value = structured.get(name)
            if value:
                hint = re.compile(PATIENT_HINTS[name], re.IGNORECASE)
                hinted = [b for b in body if hint.search(b.get("text") or "")]
                # A one-letter value ("M") is only trusted on a labelled line
                sources = hinted if len(str(value)) < 2 else hinted + [b for b in body if all(b is not h for h in hinted)]
                fields.append(self._field("patient", "patient", name, str(value), sources, row_of))

        for i, med in enumerate(structured.get("medications") or [], 1):
            sources = [by_id[s] for s in med.get("source_blocks") or [] if s in by_id]
            group = f"medication_{i}"
            drug_block = None
            for name in MED_FIELDS:
                value = med.get(name)
                if not value:
                    continue
                normalized = med.get("normalized_drug") if name == "drug" else None
                f = self._field("medication", group, name, str(value), sources, row_of, normalized=normalized,
                                issues=self._med_issues(name, med), anchor=drug_block,
                                listed_drug=med.get("normalized_drug") if name == "drug" else None)
                if name == "drug":
                    drug_block = by_id.get(f["source_blocks"][0]) if f["source_blocks"] else None
                f["label"] = med.get("drug") or "medication"
                fields.append(f)

        for i, lab in enumerate(structured.get("lab_results") or [], 1):
            sources = [by_id[s] for s in lab.get("source_blocks") or [] if s in by_id]
            for name in LAB_FIELDS:
                value = lab.get(name)
                if value:
                    f = self._field("lab_result", f"lab_result_{i}", name, str(value), sources, row_of)
                    f["label"] = lab.get("test") or "lab result"
                    fields.append(f)

        seen = {_compact(str(structured.get(n))) for n in PATIENT_FIELDS if structured.get(n)}
        for i, kv in enumerate(structured.get("key_values") or [], 1):
            if _compact(str(kv.get("value") or "")) in seen:
                continue  # "Patient: John Doe" is already the patient_name field
            sources = [by_id[s] for s in kv.get("source_blocks") or [] if s in by_id]
            f = self._field("key_value", f"key_value_{i}", kv.get("key") or "value", str(kv.get("value") or ""),
                            sources, row_of, critical=bool(ALLERGY_KEY.search(kv.get("key") or "")))
            fields.append(f)

        if structured.get("follow_up"):
            fields.append(self._field("encounter", "encounter", "follow_up", str(structured["follow_up"]), body, row_of))
        return fields

    # ------------------------------------------------------------------
    @staticmethod
    def _med_issues(name: str, med: Dict[str, Any]) -> List[str]:
        """The medication's validation findings that concern this attribute."""
        out = []
        for issue in med.get("issues") or []:
            low = issue.lower()
            if (name == "drug" and "drug" in low) or (name == "strength" and "strength" in low) \
                    or (name == "frequency" and "frequency" in low) or (name == "duration" and "duration" in low):
                out.append(issue)
        return out

    def _field(self, category: str, group: str, name: str, value: str, sources: List[Dict[str, Any]],
               row_of: Dict[int, int], normalized: Optional[str] = None, issues: Optional[List[str]] = None,
               anchor: Optional[Dict[str, Any]] = None, critical: Optional[bool] = None,
               listed_drug: Optional[str] = None) -> Dict[str, Any]:
        block, span = _locate(value, sources)
        blocks = [block] if block is not None else []
        raw = _revert(value, blocks)
        corrected = raw != value
        if normalized and _compact(normalized) == _compact(value):
            normalized = value  # the lexicon's spelling of what the line now says: keep the line's casing
        if normalized and _compact(normalized) == _compact(raw):
            normalized = None
        if normalized is None and corrected:
            normalized = value  # the auto-corrected reading is a suggestion, not the reading
        is_critical = critical if critical is not None else name in CRITICAL.get(category, set())

        conf = float(block.get("confidence") or 0.0) if block is not None else 0.0
        flags = _flags_for(block, span, raw) if block is not None else []
        reasons: List[str] = []
        if block is None:
            reasons.append("Source line not found on the page")
        elif conf < (self.critical_conf if is_critical else self.field_conf):
            reasons.append(f"Line read with low confidence ({conf:.0%})")
        by_ai = corrected and block is not None and any(
            c.get("by") == "ai" and c.get("to") and c["to"].lower() in value.lower()
            for c in block.get("corrections") or [])
        if by_ai:
            reasons.append(f'Local AI corrected "{raw}" to "{value}". Is this correct?')
        elif corrected:
            reasons.append(f'Read as "{raw}"; spelling was corrected automatically')
        if normalized and not corrected:
            reasons.append(f'Matched to "{normalized}" by the drug list; the page reads "{raw}"')
        for f in flags:
            if f.get("kind") in ("corrected", "ai_corrected") and corrected:
                continue
            reasons.append(f'"{f.get("word")}": {f.get("reason") or f.get("kind")}')
        # Cross-reader check on critical values: the value must also be in the other recogniser's reading
        disagreement = None
        if is_critical and block is not None and len(_compact(raw)) >= 2:
            others = _other_readings(block)
            if not others and self._second_read is not None:
                key = block.get("id", id(block))
                if key not in self._second_cache:
                    try:
                        self._second_cache[key] = self._second_read(block)
                    except Exception:
                        self._second_cache[key] = None
                others = _other_readings(block, self._second_cache[key])
            # A drug read exactly as a listed drug is settled by the list, not by the weaker reader's spelling
            exact_drug = name == "drug" and category == "medication" and normalized is None and bool(listed_drug)
            if others and not exact_drug and not any(
                    _compact(raw) in _compact(o) or (normalized and _compact(normalized) in _compact(o)) for o in others):
                # Only a comparable, possible reading counts: a garble ("PE63") or an impossible date says nothing
                disagreement = next((c for c in (_closest_span(raw, o) for o in others) if c and _plausible(name, c)), None)
                if disagreement:
                    reasons.append(f'The other recogniser read this differently ("{disagreement}")')
        reasons.extend(issues or [])
        if block is not None and block.get("needs_review"):
            reasons.append("The whole line is marked for checking")
        if anchor is not None and block is not None and block is not anchor:
            gap = row_of.get(id(block), 0) - row_of.get(id(anchor), 0)
            if gap > FAR_ROWS or gap < 0:
                reasons.append("Read from a line away from its medicine; check it belongs to this one")
        reasons = list(dict.fromkeys(reasons))
        # Only failed checks route a non-critical field; for a critical one any doubt does
        needs_review = bool(reasons) if is_critical else bool(block is None or conf < self.field_conf or flags)

        alternatives = []
        for f in flags:
            for s in f.get("suggestions") or []:
                if s not in alternatives and s != raw:
                    alternatives.append(s)
        if disagreement and disagreement != raw and disagreement not in alternatives:
            alternatives.insert(0, disagreement)
        if corrected and raw not in alternatives:
            alternatives.insert(0, raw)

        return {
            "id": f"{group}.{name}",
            "category": category,
            "group": group,
            "field_name": name,
            "critical": is_critical,
            "raw_value": raw,
            "normalized_value": normalized,
            "confirmed_value": None,
            "value": value,
            "source_page": int(block.get("page", 1)) if block is not None else None,
            "source_bbox": [int(v) for v in block["bbox"][:4]] if block is not None and block.get("bbox") else None,
            "normalized_bbox": block.get("normalized_bbox") if block is not None else None,
            "source_span": list(span) if span else None,
            "source_blocks": [block.get("id")] if block is not None else [],
            "source_text": (block.get("raw_text") or block.get("text")) if block is not None else None,
            "engine": (block.get("text_provenance") or block.get("source") or "ocr") if block is not None else None,
            "recognition_confidence": round(conf, 4),
            "alternatives": alternatives[:5],
            "review_reasons": reasons if (needs_review or is_critical) else [],
            "verification_status": "needs_review" if needs_review else "unverified",
        }


def document_reliability(blocks: List[Dict[str, Any]], fields: List[Dict[str, Any]],
                         unread_lines: List[Dict[str, Any]], review_summary: Optional[Dict[str, Any]] = None
                         ) -> Dict[str, Any]:
    """
    The page verdict, with recognition confidence, field checks and verification kept apart.
      status  ready            every critical field passed its checks and nothing was left unread
              review_required  a critical field needs review, or lines were left unread
              low_quality      most text was read with low confidence: rescan or type it in
    `ready` is not `verified`: it means no automated check failed. Only a reviewer confirms.
    """
    text_blocks = [b for b in blocks if (b.get("text") or "").strip() and b.get("role") != "signature"]
    confs = [float(b.get("confidence") or 0.0) for b in text_blocks]
    chars = sum(len(b["text"]) for b in text_blocks) or 1
    low_chars = sum(len(b["text"]) for b in text_blocks if float(b.get("confidence") or 0) < 0.6)
    flagged_lines = sum(1 for b in text_blocks if b.get("review") or b.get("needs_review"))
    critical = [f for f in fields if f.get("critical")]
    critical_review = [f for f in critical if f.get("verification_status") == "needs_review"]
    review = [f for f in fields if f.get("verification_status") == "needs_review"]
    confirmed = [f for f in fields if f.get("verification_status") == "confirmed"]

    if not text_blocks or low_chars / chars > 0.5:
        status = "low_quality"
    elif critical_review or unread_lines:
        status = "review_required"
    else:
        status = "ready"
    parts = []
    if critical:
        parts.append(f"{len(critical) - len(critical_review)} of {len(critical)} critical fields passed checks")
    if unread_lines:
        parts.append(f"{len(unread_lines)} line(s) could not be read")
    if flagged_lines:
        parts.append(f"{flagged_lines} of {len(text_blocks)} lines have words to check")
    return {
        "status": status,
        "summary": "; ".join(parts) or ("No text found" if not text_blocks else "No checks failed"),
        "ocr_confidence": round(sum(confs) / len(confs), 4) if confs else 0.0,
        "lowest_line_confidence": round(min(confs), 4) if confs else 0.0,
        "low_confidence_text_share": round(low_chars / chars, 4),
        "lines": len(text_blocks),
        "lines_with_flags": flagged_lines,
        "unread_lines": len(unread_lines),
        "flagged_words": int((review_summary or {}).get("flagged_words", 0)),
        "fields": len(fields),
        "fields_to_review": len(review),
        "critical_fields": len(critical),
        "critical_fields_to_review": len(critical_review),
        "critical_fields_passed": round((len(critical) - len(critical_review)) / len(critical), 4) if critical else None,
        "fields_confirmed": len(confirmed),
    }
