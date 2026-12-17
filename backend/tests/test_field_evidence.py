"""Field-level evidence: raw / suggested / confirmed values, source boxes, review routing, page verdict."""
from app.ai.ocr.field_evidence import EvidenceBuilder, document_reliability
from app.ai.ocr.medical_structurer import MedicalStructurer

LEXICON = ["amoxicillin", "paracetamol", "metformin"]


def _block(i, text, conf=0.97, **extra):
    return {"id": f"b{i}", "text": text, "confidence": conf, "bbox": [10, 40 * i, 400, 40 * i + 30],
            "normalized_bbox": [0.01, 0.04 * i, 0.4, 0.04 * i + 0.03], "page": 1, "reading_order": i, **extra}


def _fields(blocks):
    structured = MedicalStructurer(LEXICON, ["patient", "with", "food"]).extract(blocks)
    return {f["id"]: f for f in EvidenceBuilder().build(blocks, structured)}, structured


def test_confident_printed_fields_pass_with_their_source_box():
    blocks = [_block(0, "Patient: John Doe  Age: 38"), _block(1, "Tab Paracetamol 650mg 1-0-1 x 5 days")]
    fields, _ = _fields(blocks)
    drug = fields["medication_1.drug"]
    assert drug["raw_value"] == "Paracetamol" and drug["normalized_value"] is None
    assert drug["confirmed_value"] is None and drug["verification_status"] == "unverified"
    assert drug["source_bbox"] == [10, 40, 400, 70] and drug["source_blocks"] == ["b1"] and drug["source_page"] == 1
    assert fields["medication_1.strength"]["value"] == "650mg"
    assert fields["patient.patient_name"]["source_blocks"] == ["b0"]
    assert all(f["critical"] for k, f in fields.items() if k.endswith((".drug", ".strength", ".age")))


def test_auto_correction_keeps_the_reading_as_raw_and_the_fix_as_a_suggestion():
    blocks = [_block(1, "Tab Amoxicillin 500mg 1-0-1", raw_text="Tab Amoxcilin 500mg 1-0-1",
                     corrections=[{"from": "Amoxcilin", "to": "Amoxicillin"}])]
    drug = _fields(blocks)[0]["medication_1.drug"]
    assert drug["raw_value"] == "Amoxcilin"
    assert drug["normalized_value"] == "Amoxicillin"
    assert drug["verification_status"] == "needs_review"
    assert "Amoxcilin" in drug["alternatives"]
    assert any("corrected automatically" in r for r in drug["review_reasons"])
    assert drug["source_text"] == "Tab Amoxcilin 500mg 1-0-1"


def test_low_confidence_or_flagged_dose_goes_to_review():
    blocks = [_block(1, "Tab Metformin 500mg 1-0-1", conf=0.62,
                     review=[{"word": "500mg", "start": 14, "end": 19, "kind": "ambiguous", "suggestions": ["50mg"],
                              "reason": "The two recognisers read this word differently"}])]
    fields, _ = _fields(blocks)
    strength = fields["medication_1.strength"]
    assert strength["verification_status"] == "needs_review"
    assert "50mg" in strength["alternatives"]
    assert any("low confidence" in r for r in strength["review_reasons"])


def test_approximate_drug_match_is_a_suggestion_not_a_replacement():
    blocks = [_block(1, "Tab Amoxycilin 500mg 1-0-1")]
    fields, structured = _fields(blocks)
    drug = fields["medication_1.drug"]
    assert drug["value"] == drug["raw_value"] == "Amoxycilin"  # the page's reading stays the value
    if structured["medications"][0].get("normalized_drug"):
        assert drug["normalized_value"] and drug["verification_status"] == "needs_review"


def test_dose_read_far_from_its_medicine_is_questioned():
    blocks = [_block(1, "Tab Paracetamol 650mg"), _block(2, "Patient advised rest"), _block(3, "Drink fluids"),
              _block(4, "Walk daily"), _block(5, "1-0-1 x 5 days")]
    structured = {"medications": [{"drug": "Paracetamol", "normalized_drug": "paracetamol", "strength": "650mg",
                                   "frequency": "1-0-1", "source_blocks": ["b1", "b5"], "issues": []}]}
    fields = {f["id"]: f for f in EvidenceBuilder().build(blocks, structured)}
    freq = fields["medication_1.frequency"]
    assert freq["source_blocks"] == ["b5"]
    assert freq["verification_status"] == "needs_review"
    assert any("away from its medicine" in r for r in freq["review_reasons"])


def test_patient_field_duplicated_as_key_value_is_reported_once():
    fields, _ = _fields([_block(0, "Patient: John Doe")])
    assert "patient.patient_name" in fields
    assert not any(f["category"] == "key_value" and f["value"] == "John Doe" for f in fields.values())


def test_allergy_key_value_is_critical():
    blocks = [_block(0, "Allergies: Penicillin", conf=0.7)]
    structured = {"key_values": [{"key": "Allergies", "value": "Penicillin", "source_blocks": ["b0"]}]}
    f = EvidenceBuilder().build(blocks, structured)[0]
    assert f["critical"] and f["verification_status"] == "needs_review"


def test_reliability_separates_confidence_from_field_checks():
    good = [_block(0, "Tab Paracetamol 650mg 1-0-1", conf=0.99)]
    fields, _ = _fields(good)
    rel = document_reliability(good, list(fields.values()), [], {})
    assert rel["status"] == "ready" and rel["critical_fields_to_review"] == 0

    # Confident characters, one doubtful dose: high OCR confidence, still review_required
    doubtful = [_block(0, "Tab Paracetamol 650mg 1-0-1", conf=0.99,
                       review=[{"word": "650mg", "start": 16, "end": 21, "kind": "ambiguous", "suggestions": ["50mg"]}])]
    fields, _ = _fields(doubtful)
    rel = document_reliability(doubtful, list(fields.values()), [], {})
    assert rel["ocr_confidence"] > 0.95 and rel["status"] == "review_required"

    rel = document_reliability(good, [], [{"reading": "??", "confidence": 0.2}], {})
    assert rel["status"] == "review_required" and rel["unread_lines"] == 1

    poor = [_block(0, "illegible scrawl here", conf=0.3)]
    assert document_reliability(poor, [], [], {})["status"] == "low_quality"


def test_no_structured_output_gives_no_fields():
    assert EvidenceBuilder().build([_block(0, "hello")], None) == []


def test_other_recogniser_disagreeing_on_a_dose_digit_routes_it_with_the_alternative():
    blocks = [_block(1, "Tab Paracetamol 70 mg 1-0-1")]
    structured = {"medications": [{"drug": "Paracetamol", "normalized_drug": "paracetamol", "strength": "70mg",
                                   "frequency": "1-0-1", "source_blocks": ["b1"], "issues": []}]}
    asked = []
    def second(block):
        asked.append(block["id"])
        return "Tab Paracetamol 10 mg 1-0-1"
    fields = {f["id"]: f for f in EvidenceBuilder().build(blocks, structured, second_read=second)}
    strength = fields["medication_1.strength"]
    assert strength["verification_status"] == "needs_review"
    assert strength["alternatives"][0] == "10 mg"
    assert fields["medication_1.frequency"]["verification_status"] == "unverified"  # both readers agree
    assert asked == ["b1"]  # one second read per line, shared by its fields


def test_weaker_readers_noise_does_not_raise_review():
    # The losing reading garbles a listed drug and writes an impossible date: neither is evidence
    blocks = [_block(0, "Date: 2024-12-16", readings={"ppocr": "Dale: 2024-12-76", "trocr": "Date: 2024-12-16"}),
              _block(1, "Tab Atorvastatin 10mg", readings={"ppocr": "Tab Atorvastalin 10mg", "trocr": "Tab Atorvastatin 10mg"})]
    structured = {"date": "2024-12-16",
                  "medications": [{"drug": "Atorvastatin", "normalized_drug": "atorvastatin", "strength": "10mg",
                                   "source_blocks": ["b1"], "issues": []}]}
    fields = {f["id"]: f for f in EvidenceBuilder().build(blocks, structured)}
    assert fields["patient.date"]["verification_status"] == "unverified"
    assert fields["medication_1.drug"]["verification_status"] == "unverified"


def test_name_read_differently_by_the_two_recognisers_is_routed():
    blocks = [_block(0, "Patient: Wei Jo", conf=0.9, readings={"ppocr": "Patient: Wei Li", "trocr": "Patient: Wei Jo"})]
    f = EvidenceBuilder().build(blocks, {"patient_name": "Wei Jo"})[0]
    assert f["verification_status"] == "needs_review" and "Wei Li" in f["alternatives"]


def test_age_is_located_as_a_whole_token_not_inside_a_date():
    blocks = [_block(0, "Date: 2024-12-16"), _block(1, "Name: A B, Apr: 12")]
    f = EvidenceBuilder().build(blocks, {"age": "12"})[0]
    assert f["source_blocks"] == ["b1"]


def test_an_ai_word_correction_shows_the_reading_and_asks_for_confirmation():
    blocks = [_block(1, "Tab Amoxicillin 500mg 1-0-1", raw_text="Tab Amoxcilin 500mg 1-0-1",
                     corrections=[{"from": "Amoxcilin", "to": "Amoxicillin", "by": "ai"}],
                     review=[{"word": "Amoxicillin", "start": 4, "end": 15, "kind": "ai_corrected",
                              "original": "Amoxcilin", "suggestions": ["Amoxcilin"],
                              "reason": 'Local AI corrected "Amoxcilin" to "Amoxicillin". Is this correct?'}])]
    drug = _fields(blocks)[0]["medication_1.drug"]
    assert drug["raw_value"] == "Amoxcilin" and drug["verification_status"] == "needs_review"
    assert "Amoxcilin" in drug["alternatives"]
    assert sum("Local AI corrected" in r for r in drug["review_reasons"]) == 1


def test_page_text_is_rebuilt_from_corrected_blocks():
    from app.ai.pipeline.pipeline_controller import blocks_text
    blocks = [{"text": "Tab A", "page": 1, "reading_order": 1, "line_number": 1},
              {"text": "1-0-1", "page": 1, "reading_order": 2, "line_number": 1},
              {"text": "x 5 days", "page": 1, "reading_order": 3, "line_number": 2}]
    assert blocks_text(blocks) == "Tab A  1-0-1\nx 5 days"
    assert blocks_text(blocks, 2).startswith("--- Page 1 ---\n")
