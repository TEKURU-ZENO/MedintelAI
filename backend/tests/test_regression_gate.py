"""The gold regression gate flags pages and groups that got worse beyond run-to-run noise."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
from check_regression import compare  # noqa: E402


def _report(cer_a, cer_b, f1_a=0.9):
    pages = {"rx_a": {"line_cer": cer_a, "word_f1": 0.9, "field_f1": f1_a}, "rx_b": {"line_cer": cer_b, "word_f1": 0.9, "field_f1": None}}
    mean = (cer_a + cer_b) / 2
    return {"pages": pages, "summary": {"rx": {"pages": 2, "line_cer": mean, "field_f1": f1_a}}}


def test_noise_passes_and_real_regressions_fail():
    base = _report(0.10, 0.20)
    assert compare(base, _report(0.101, 0.199)) == []
    problems = compare(base, _report(0.18, 0.20))
    assert any("rx_a: line CER" in p for p in problems) and any("group rx" in p for p in problems)
    assert any("field_f1" in p for p in compare(base, _report(0.10, 0.20, f1_a=0.8)))


def test_partial_run_checks_only_its_pages():
    base = _report(0.10, 0.20)
    cur = {"pages": {"rx_a": {"line_cer": 0.10, "word_f1": 0.9, "field_f1": 0.9}}, "summary": {}}
    assert compare(base, cur) == []
