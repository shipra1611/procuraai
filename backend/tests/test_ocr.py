"""OCR path for scanned purchase orders (the OCR tests are skipped when tesseract is not installed)."""
import random

import pytest

from app.ai.llm import MockLLM
from app.extraction import ocr as ocr_mod
from app.extraction.baseline import parse_lines, parse_pdf
from app.extraction.calibration import Calibrator
from app.extraction.ocr import clean_ocr_row, is_scanned, ocr_lines, tesseract_available
from app.extraction.pdfgen import render_po_pdf, scan_pdf
from app.extraction.pipeline import ExtractionPipeline
from scripts.generate_synthetic import generate

MASTER, ROWS = generate(12, seed=9, defect_rate=0.3)
needs_tesseract = pytest.mark.skipif(not tesseract_available(), reason="tesseract not installed")


def make(i=0, tpl="T1", level=1, seed=3):
    rng = random.Random(seed)
    pdf = render_po_pdf(ROWS[i]["po"], MASTER, tpl, rng, 0)
    return pdf, scan_pdf(pdf, rng, level)


def test_scanned_detection_and_simulator_removes_text_layer():
    text_pdf, scanned = make(0)
    assert not is_scanned(text_pdf)
    assert is_scanned(scanned)
    assert parse_pdf(scanned).lines == [] and parse_pdf(scanned).po_number is None   # no text layer to read


def test_sku_digit_repair_is_limited_to_sku_codes():
    assert clean_ocr_row("4 SKUO01 Cotton Bracket 10 174.25") == "4 SKU001 Cotton Bracket 10 174.25"
    assert clean_ocr_row("SKU-0O5 x") == "SKU005 x"
    assert clean_ocr_row("Grand Total 4O0.50") == "Grand Total 4O0.50"        # amounts are never 'repaired'


@needs_tesseract
@pytest.mark.parametrize("tpl", ["T1", "T2", "T3"])
@pytest.mark.parametrize("level", [0, 1])
def test_ocr_reads_clean_and_mild_scans_exactly(tpl, level):
    g = ROWS[0]["po"]
    _, scanned = make(0, tpl, level)
    po = parse_lines(ocr_lines(scanned)[0])
    from app.extraction.pipeline import check_skus
    check_skus(po, set(MASTER["products"]))      # the pipeline repairs one-character SKU slips against the master
    assert po.po_number == g["po_number"]
    assert [(l.sku, l.qty, str(l.unit_price)) for l in po.lines] == [(l["sku"], l["qty"], str(l["unit_price"])) for l in g["lines"]]
    assert str(po.total) == str(g["stated_total"])


async def test_scanned_pdf_without_ocr_fails_safe(monkeypatch):
    monkeypatch.setattr("app.extraction.pipeline.tesseract_available", lambda: False)
    _, scanned = make(0)
    r = await ExtractionPipeline(Calibrator.load(), scan_calibrator=Calibrator.load()).extract(scanned)
    assert r.route == "reject" and any("OCR unavailable" in w for w in r.po.warnings)


async def test_vision_fallback_used_for_scans_and_accepted_only_if_it_scores_higher(monkeypatch):
    monkeypatch.setattr("app.extraction.pipeline.tesseract_available", lambda: False)   # OCR cannot help here
    g = ROWS[0]["po"]
    answer = dict(po_number=g["po_number"], supplier_name=MASTER["suppliers"][g["supplier_id"]]["name"],
                  buyer_state=g["buyer_state"], tax_type=g["tax_type"], subtotal=str(g["stated_subtotal"]),
                  tax=str(g["stated_tax"]), total=str(g["stated_total"]),
                  lines=[dict(line_no=l["line_no"], sku=l["sku"], qty=l["qty"], unit_price=str(l["unit_price"]),
                              gst_rate=str(l["gst_rate"]), tax_amount=str(l["tax_amount"])) for l in g["lines"]])
    llm = MockLLM(json_handler=lambda *a: answer)
    _, scanned = make(0)
    r = await ExtractionPipeline(Calibrator.load(), llm=llm, scan_calibrator=Calibrator.load()).extract(scanned)
    assert r.extractor == "llm:mock+vision" and r.po.po_number == g["po_number"]
    assert llm.calls[0][0] == "vision"
    # a model that returns garbage does not displace the (empty) baseline into 'auto'
    bad = MockLLM(json_handler=lambda *a: {})
    r2 = await ExtractionPipeline(Calibrator.load(), llm=bad, scan_calibrator=Calibrator.load()).extract(scanned)
    assert r2.route != "auto"


def test_text_pdfs_are_not_sent_down_the_ocr_path():
    text_pdf, _ = make(0)
    assert not ocr_mod.is_scanned(text_pdf)


def test_sku_check_repairs_one_edit_and_flags_unknown():
    from app.extraction.models import ExLine, ExtractedPO
    from app.extraction.pipeline import check_skus
    known = {"SKU001", "SKU012", "SKU024"}
    po = ExtractedPO(lines=[ExLine(line_no=1, sku="SKU0001"), ExLine(line_no=2, sku="SKU012")])
    assert check_skus(po, known) and po.lines[0].sku == "SKU001" and any("repaired" in w for w in po.warnings)
    po = ExtractedPO(lines=[ExLine(line_no=1, sku="SKU777")])
    assert not check_skus(po, known) and po.lines[0].sku == "SKU777" and any("unknown sku" in w for w in po.warnings)
    po = ExtractedPO(lines=[ExLine(line_no=1, sku="SKU002")])        # one edit from SKU001 AND SKU012? -> ambiguous
    assert check_skus(po, {"SKU001", "SKU003"}) is False and po.lines[0].sku == "SKU002"


async def test_unknown_sku_is_never_auto():
    from app.extraction.pipeline import ExtractionPipeline
    from app.resolution.matcher import Matcher
    pdf = render_po_pdf(ROWS[1]["po"], MASTER, "T2", random.Random(1), 0)
    m = Matcher({k: v["name"] for k, v in MASTER["suppliers"].items()})
    cal = Calibrator.load()
    assert (await ExtractionPipeline(cal).extract(pdf, m)).route == "auto"
    assert (await ExtractionPipeline(cal).extract(pdf, m, known_skus={"SKU999"})).route == "review"
