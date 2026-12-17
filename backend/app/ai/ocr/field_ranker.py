"""
Local vision-language check of critical fields: the model ranks candidate values, it does not write them.

For each critical field (patient name, age, sex, date; a medicine's drug, strength, frequency, duration...)
the model looks at the line image and is asked for that one value. Its answer is used in two ways:

  candidates   the value as read, the uncorrected reading, the drug-list match, the other recogniser's
               reading and the reviewer suggestions, plus the model's own answer when it stays close to what
               was read. Each candidate is scored as the model's complete answer (log-probability), and the
               scores become probabilities over the candidates.
  verdict      agrees     the model's top candidate is the current value with probability >= agree_p.
                          Soft doubts (low line confidence, the two recognisers disagreeing, a flagged word on
                          the line) are then settled, and the field can pass without review. Hard reasons (line
                          not found, drug-list match, spelling auto-corrected, a validation issue, a dose read
                          far from its medicine) still send it to review.
               disagrees  another candidate wins with probability >= disagree_p: the field goes to review with
                          that candidate first among the alternatives, even if every other check passed.
               unsure     neither: the field keeps the routing it had.

By default nothing here changes `value`. In correct-then-flag mode (`correct=True`, HTR_AI_CORRECT=1) a
"disagrees" verdict on a name, or on a text field where another source has the same reading (never on a
number; see `may_correct`), puts the model's reading into `value`, keeps the as-read value in `ai_check.original` and
first among the alternatives (one click back), and asks the reviewer "is this correct?"; the field always goes
to review. `confirmed_value` is only ever set by a person. The result is kept on the field as `ai_check`
(model, verdict, candidates with probabilities) so the reviewer can see why.
The model runs on this machine only.
"""
import difflib
import math
import re
from typing import Any, Callable, Dict, List, Optional, Sequence

import numpy as np

DEFAULT_PARAMS: Dict[str, float] = {
    "agree_p": 0.90,        # top candidate is the current value at least this sure -> soft doubts settled
    "disagree_p": 0.80,     # another candidate at least this sure -> routed to review
    "min_similarity": 0.5,  # the model's own answer joins the candidates only this close to what was read
}

FIELD_QUESTIONS = {
    "patient_name": "the patient's name",
    "age": "the patient's age (number only)",
    "sex": "the patient's sex",
    "date": "the date",
    "doctor": "the doctor's name",
    "weight": "the weight",
    "drug": "the medicine name",
    "strength": "the medicine strength (dose)",
    "frequency": "how often the medicine is taken",
    "duration": "how long the medicine is taken",
    "timing": "when the medicine is taken",
    "route": "the route of the medicine",
    "concentration": "the concentration",
    "test": "the lab test name",
    "value": "the lab result value",
    "unit": "the unit of the lab result",
    "reference_range": "the reference range",
}

NAME_FIELDS = {"patient_name", "doctor"}

# Review reasons the model can settle by reading the image; anything else needs a person
SOFT_REASONS = (
    re.compile(r"^Line read with low confidence"),
    re.compile(r"^The other recogniser read this differently"),
    re.compile(r"^The whole line is marked for checking"),
    re.compile(r'^"[^"]*": (?!Local AI corrected)'),  # a word flagged on the line (an AI correction needs a person)
)


def _compact(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", (text or "").lower())


def question_for(field: Dict[str, Any]) -> str:
    what = FIELD_QUESTIONS.get(field.get("field_name"), (field.get("field_name") or "value").replace("_", " "))
    return (f"This image is one line from a medical document. What is {what} written on it? "
            "Answer with exactly what is written, nothing else.")


_LABEL = re.compile(r"^\s*[A-Za-z][A-Za-z .']{0,24}:\s*")
_PREFIX = re.compile(r"^\s*(?:mr|mrs|ms|miss|dr|master|baby|tab|tabs|cap|caps|syp|syr|inj|oint|gel)\b\.?\s+", re.IGNORECASE)


def clean_answer(field: Dict[str, Any], answer: Optional[str]) -> Optional[str]:
    """The model's answer without a copied label ("Date: ...") when the value itself has none."""
    answer = (answer or "").strip().strip('"').strip()
    value = field.get("value") or ""
    if answer and ":" not in value:
        answer = _LABEL.sub("", answer, count=1).strip()
    if answer and not _PREFIX.match(value):
        answer = _PREFIX.sub("", answer, count=1).strip()
    return answer or None


def _extends(answer: str, known: Sequence[str]) -> bool:
    """The answer is a known reading plus neighbouring words ("1-0-1 x5days" for "1-0-1"): not a new reading."""
    a = _compact(answer)
    return any(_compact(k) and _compact(k) != a and _compact(k) in a for k in known if k)


def _plausible_answer(field: Dict[str, Any], answer: str) -> bool:
    """The model's own answer is a candidate only if it is close to what was read and the same kind of value."""
    if not answer or len(answer) > 3 * max(4, len(field.get("value") or "")):
        return False
    read = [field.get("value"), field.get("raw_value"), field.get("normalized_value")] + list(field.get("alternatives") or [])
    close = max(difflib.SequenceMatcher(None, _compact(answer), _compact(r)).ratio() for r in read if r) if any(read) else 0
    if close < DEFAULT_PARAMS["min_similarity"]:
        return False
    has_digit = bool(re.search(r"\d", field.get("value") or ""))
    return has_digit == bool(re.search(r"\d", answer))


def candidates_for(field: Dict[str, Any], answer: Optional[str] = None) -> List[str]:
    out: List[str] = []
    seen = set()
    pool = [field.get("value"), field.get("raw_value"), field.get("normalized_value")] + list(field.get("alternatives") or [])
    answer = clean_answer(field, answer)
    if answer and not _extends(answer, pool) and _plausible_answer(field, answer):
        pool.append(answer)
    for c in pool:
        c = (c or "").strip()
        key = _compact(c)
        if c and key and key not in seen:
            seen.add(key)
            out.append(c)
    return out


_NUM_UNIT = re.compile(r"(\d)\s*(mg|mcg|g|ml|iu|units?|%|days?|weeks?|months?|hrs?|hours?)\b", re.IGNORECASE)


def scoring_form(text: str) -> str:
    """One spelling style for scoring ("10mg" -> "10 mg"): the model ranks what is written, not how it is spaced."""
    return re.sub(r"\s+", " ", _NUM_UNIT.sub(r"\1 \2", text or "")).strip()


def softmax(scores: Sequence[float]) -> List[float]:
    if not scores:
        return []
    top = max(scores)
    exp = [math.exp(s - top) for s in scores]
    total = sum(exp)
    return [e / total for e in exp]


class FieldRanker:
    def __init__(self, reader, params: Optional[Dict[str, float]] = None, correct: bool = False):
        self.reader = reader
        self.params = {**DEFAULT_PARAMS, **(params or {})}
        self.correct = correct

    @staticmethod
    def wants_check(field: Dict[str, Any]) -> bool:
        return bool(field.get("critical") and field.get("source_bbox") and (field.get("value") or "").strip()
                    and field.get("confirmed_value") is None)

    @staticmethod
    def may_correct(field: Dict[str, Any], new: str) -> bool:
        """
        Whether correct-then-flag may put `new` in as the value (it is still flagged for a person either way):
          numbers (dose, age, date...)  never; the AI's reading is the first suggestion instead. On the test set
                                        a contrary ranking turned a right age 61 into 67
          names (patient, doctor)       the model's own reading may be used: no list holds the right spelling
          anything else (drug names...) only a reading another source produced (the other recogniser, the drug
                                        list, the review); the model invents drug spellings ("Losartan" ->
                                        "Losaran", "Levothyroxine" -> "Lorithryxine")
        """
        if re.search(r"\d", (field.get("value") or "") + new):
            return False
        if field.get("field_name") in NAME_FIELDS:
            return True
        return any(_compact(c) == _compact(new) for c in candidates_for(field, None))

    def verdict(self, field: Dict[str, Any], ranked: List[Dict[str, Any]], answer: Optional[str] = None) -> str:
        if not ranked:
            return "unsure"
        top = ranked[0]
        if _compact(top["value"]) == _compact(field["value"]):
            return "agrees" if top["probability"] >= self.params["agree_p"] else "unsure"
        said = clean_answer(field, answer)
        if said and _compact(said) == _compact(field["value"]):
            return "unsure"  # its own reading matches the value: a ranking against it is not to be trusted
        return "disagrees" if top["probability"] >= self.params["disagree_p"] else "unsure"

    def apply(self, field: Dict[str, Any], ranked: List[Dict[str, Any]], answer: Optional[str]) -> str:
        verdict = self.verdict(field, ranked, answer)
        field["ai_check"] = {"model": getattr(self.reader, "model_id", "local VLM"), "verdict": verdict,
                             "answer": answer, "candidates": ranked}
        reasons = list(field.get("review_reasons") or [])
        if verdict == "disagrees":
            top = ranked[0]
            alts = [a for a in (field.get("alternatives") or []) if _compact(a) != _compact(top["value"])]
            if self.correct and self.may_correct(field, top["value"]):
                original = field["value"]
                field["ai_check"]["original"] = original
                field["value"] = top["value"]
                reasons.append(f'Local AI corrected "{original}" to "{top["value"]}" ({top["probability"]:.0%}). '
                               'Is this correct?')
                alts = [original] + [a for a in alts if _compact(a) != _compact(original)]
            else:
                reasons.append(f'Local AI reads this as "{top["value"]}" ({top["probability"]:.0%}); check the page')
                alts = [top["value"]] + alts
            field["alternatives"] = alts[:5]
            field["verification_status"] = "needs_review"
        elif verdict == "agrees" and field.get("verification_status") == "needs_review":
            hard = [r for r in reasons if not any(p.match(r) for p in SOFT_REASONS)]
            if not hard:
                field["verification_status"] = "unverified"
                field["ai_check"]["settled"] = reasons
                reasons = [f'Local AI read the image as "{ranked[0]["value"]}" '
                           f'({ranked[0]["probability"]:.0%}); earlier doubts settled']
        field["review_reasons"] = list(dict.fromkeys(reasons))
        return verdict

    def check(self, fields: List[Dict[str, Any]],
              crop_for: Callable[[Dict[str, Any]], Optional[np.ndarray]]) -> Dict[str, int]:
        """Checks every critical field it can see; returns counts by verdict."""
        todo, crops, prompts = [], [], []
        for f in fields:
            if not self.wants_check(f):
                continue
            crop = crop_for(f)
            if crop is None or crop.size == 0:
                continue
            todo.append((f, crop))
            crops.append(crop)
            prompts.append(question_for(f))
        counts = {"checked": 0, "agrees": 0, "disagrees": 0, "unsure": 0, "settled": 0}
        if not todo:
            return counts
        # Field values are short; two lines at a time keeps an 8B model inside an 8 GB GPU next to the OCR models
        answers = self.reader.read(crops, prompts=prompts, batch_size=2, max_new_tokens=24)
        for (f, crop), prompt, (answer, _conf) in zip(todo, prompts, answers):
            cands = candidates_for(f, answer)
            try:
                scores = self.reader.score(crop, prompt, [scoring_form(c) for c in cands]) if len(cands) > 1 else [0.0]
            except Exception:
                continue
            probs = softmax(scores)
            ranked = sorted(({"value": c, "probability": round(p, 4)} for c, p in zip(cands, probs)),
                            key=lambda r: -r["probability"])
            before = f.get("verification_status")
            verdict = self.apply(f, ranked, answer)
            counts["checked"] += 1
            counts[verdict] += 1
            counts["settled"] += int(before == "needs_review" and f["verification_status"] != "needs_review")
        return counts


def line_crop(image: np.ndarray, bbox: Sequence[float], pad_ratio: float = 0.15) -> Optional[np.ndarray]:
    if image is None or not bbox:
        return None
    x0, y0, x1, y1 = (int(round(v)) for v in bbox[:4])
    pad = int(pad_ratio * max(1, y1 - y0))
    h, w = image.shape[:2]
    crop = image[max(0, y0 - pad):min(h, y1 + pad), max(0, x0 - pad):min(w, x1 + pad)]
    return crop if crop.size else None
