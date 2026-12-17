import numpy as np

from app.ai.ocr.field_ranker import FieldRanker, candidates_for, clean_answer, question_for


class FakeReader:
    """Answers with `answers[field question]` and scores candidates from `prefs` (higher = preferred)."""
    model_id = "fake-vlm"

    def __init__(self, answer, prefs):
        self.answer, self.prefs, self.scored = answer, prefs, []

    def read(self, crops, prompts=None, batch_size=4, max_new_tokens=None):
        return [(self.answer, 0.99) for _ in crops]

    def score(self, crop, prompt, candidates):
        self.scored.append(list(candidates))
        return [self.prefs.get(c, -20.0) for c in candidates]


def field(**kw):
    base = {"id": "medication_1.strength", "field_name": "strength", "critical": True, "value": "70 mg",
            "raw_value": "70 mg", "normalized_value": None, "alternatives": [], "confirmed_value": None,
            "source_bbox": [0, 0, 10, 10], "source_page": 1, "verification_status": "unverified",
            "review_reasons": []}
    base.update(kw)
    return base


CROP = np.zeros((12, 12, 3), dtype=np.uint8)


def run(f, answer, prefs):
    reader = FakeReader(answer, prefs)
    counts = FieldRanker(reader).check([f], lambda _f: CROP)
    return counts, reader


def test_disagreement_routes_a_passed_field_without_changing_it():
    f = field()
    counts, _ = run(f, "10 mg", {"70 mg": -9.0, "10 mg": -0.1})
    assert counts["disagrees"] == 1
    assert f["verification_status"] == "needs_review"
    assert f["value"] == "70 mg" and f["confirmed_value"] is None
    assert f["alternatives"][0] == "10 mg"
    assert any("Local AI reads this as \"10 mg\"" in r for r in f["review_reasons"])


def test_agreement_settles_only_soft_doubts():
    soft = field(verification_status="needs_review", review_reasons=["Line read with low confidence (55%)"])
    run(soft, "70 mg", {"70 mg": -0.1})
    assert soft["verification_status"] == "unverified"
    assert soft["ai_check"]["settled"] == ["Line read with low confidence (55%)"]

    hard = field(verification_status="needs_review", normalized_value="Amoxicillin", value="Amoxicilin",
                 raw_value="Amoxicilin", field_name="drug",
                 review_reasons=['Matched to "Amoxicillin" by the drug list; the page reads "Amoxicilin"'])
    run(hard, "Amoxicilin", {"Amoxicilin": -0.1, "Amoxicillin": -6.0})
    assert hard["verification_status"] == "needs_review"


def test_unsure_keeps_routing():
    f = field(alternatives=["10 mg"])
    counts, _ = run(f, "70 mg", {"70 mg": -1.0, "10 mg": -1.2})
    assert counts["unsure"] == 1 and f["verification_status"] == "unverified"


def test_model_answer_far_from_the_reading_is_not_a_candidate():
    f = field(field_name="patient_name", value="John Doc", raw_value="John Doc")
    assert candidates_for(f, "Robert Smith") == ["John Doc"]
    assert candidates_for(f, "John Doe") == ["John Doc", "John Doe"]
    # a number for a name, or a name for a number, is a different kind of value
    assert candidates_for(field(), "ten mg") == ["70 mg"]


def test_labels_titles_and_extra_words_are_not_new_readings():
    assert clean_answer(field(field_name="date", value="2024-12-16"), "Date: 2024-12-16") == "2024-12-16"
    assert clean_answer(field(field_name="patient_name", value="Sachin S"), "Mr. Sachin S") == "Sachin S"
    f = field(field_name="frequency", value="1-0-1", raw_value="1-0-1")
    assert candidates_for(f, "1-0-1 x5days") == ["1-0-1"]


def test_confirmed_and_non_critical_fields_are_left_alone():
    confirmed = field(confirmed_value="70 mg")
    plain = field(critical=False)
    reader = FakeReader("10 mg", {"10 mg": 0.0})
    counts = FieldRanker(reader).check([confirmed, plain], lambda _f: CROP)
    assert counts["checked"] == 0 and "ai_check" not in confirmed and "ai_check" not in plain


def test_question_names_the_field():
    assert "medicine strength" in question_for(field())
    assert "patient's age" in question_for(field(field_name="age"))


def test_spacing_does_not_decide_and_own_answer_overrides_a_contrary_ranking():
    from app.ai.ocr.field_ranker import scoring_form
    assert scoring_form("10mg") == "10 mg" and scoring_form("5days") == "5 days"
    f = field(value="10mg", raw_value="10mg", alternatives=["70 mg"])
    counts, reader = run(f, "10 mg", {"10 mg": -4.0, "70 mg": -0.1})
    assert reader.scored[0] == ["10 mg", "70 mg"]
    assert counts["unsure"] == 1 and f["verification_status"] == "unverified"


def _correct(f, answer, prefs):
    FieldRanker(FakeReader(answer, prefs), correct=True).check([f], lambda _f: CROP)
    return f


def test_correct_mode_puts_the_ai_reading_of_a_name_in_and_keeps_the_original_one_click_away():
    f = _correct(field(id="patient.patient_name", field_name="patient_name", value="John Doc", raw_value="John Doc"),
                 "John Doe", {"John Doc": -9.0, "John Doe": -0.1})
    assert f["value"] == "John Doe" and f["ai_check"]["original"] == "John Doc"
    assert f["alternatives"][0] == "John Doc" and f["confirmed_value"] is None
    assert f["verification_status"] == "needs_review"
    assert any('corrected "John Doc" to "John Doe"' in r and "Is this correct?" in r for r in f["review_reasons"])


def test_correct_mode_never_changes_a_number_and_a_drug_only_to_a_sourced_reading():
    dose = _correct(field(), "10 mg", {"70 mg": -9.0, "10 mg": -0.1})
    assert dose["value"] == "70 mg" and dose["alternatives"][0] == "10 mg" and "original" not in dose["ai_check"]
    drug = dict(id="medication_1.drug", field_name="drug", value="Losartan", raw_value="Losartan")
    invented = _correct(field(**drug), "Losaran", {"Losartan": -9.0, "Losaran": -0.1})
    assert invented["value"] == "Losartan" and invented["verification_status"] == "needs_review"
    listed = _correct(field(**drug, alternatives=["Lisinopril"]), "Lisinopril", {"Losartan": -9.0, "Lisinopril": -0.1})
    assert listed["value"] == "Lisinopril" and listed["ai_check"]["original"] == "Losartan"


def test_an_ai_word_correction_is_not_a_soft_doubt():
    f = field(value="10 mg", verification_status="needs_review",
              review_reasons=['"10": Local AI corrected "70" to "10" (two looks at the line agree). Is this correct?'])
    run(f, "10 mg", {"10 mg": -0.01, "70 mg": -9.0})
    assert f["verification_status"] == "needs_review"
