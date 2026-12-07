"""Render purchase orders as PDFs in several layouts with controllable noise.


Labels are drawn from pools that include synonyms the baseline parser has never seen, to
produce realistic extraction failures."""
from __future__ import annotations

import io
import random
from decimal import Decimal

from reportlab.lib.pagesizes import A4
from reportlab.pdfgen import canvas

TEMPLATES = ["T1", "T2", "T3"]
LEGAL = ["", " Pvt Ltd", " Private Limited", " & Co", " Ltd", " (India)"]

POOLS = {  # label -> (known by baseline, unseen synonyms)
    "supplier": (["Supplier", "Vendor"], ["Sold By", "M/s"]),
    "subtotal": (["Subtotal", "Total before tax", "Net"], ["Taxable Value", "Basic Amount"]),
    "total": (["Grand Total", "Amount payable", "Total"], ["Invoice Value", "Net Payable"]),
    "po": (["PO No", "Purchase Order No.", "Order Ref"], ["Doc Ref"]),
}


def label(rng: random.Random, key: str, noise: int, forced: str | None = None) -> str:
    known, unseen = POOLS[key]
    if forced:
        return forced
    if noise >= 1 and rng.random() < 0.10:
        return rng.choice(unseen)
    return rng.choice(known)


def printed_supplier_name(rng: random.Random, name: str, noise: int) -> str:
    n = name
    if noise >= 1:
        n = n + rng.choice(LEGAL)
        if rng.random() < 0.3:
            n = n.upper()
        if rng.random() < 0.2:
            n = n.replace(" ", "  ").replace("  ", " ")
    if noise >= 2 and rng.random() < 0.25 and len(name) > 6:
        i = rng.randrange(1, len(n) - 2)
        n = n[:i] + n[i + 1] + n[i] + n[i + 2:]  # typo: swapped letters
    return n


def fmt_num(x, style: str) -> str:
    d = Decimal(str(x))
    s = f"{d:.2f}"
    if style == "plain":
        return s
    whole, frac = s.split(".")
    if style == "indian" and len(whole) > 3:
        head, tail = whole[:-3], whole[-3:]
        parts = []
        while len(head) > 2:
            parts.insert(0, head[-2:])
            head = head[:-2]
        if head:
            parts.insert(0, head)
        whole = ",".join(parts + [tail])
    elif style in ("comma", "rs"):
        whole = f"{int(whole):,}"
    s = f"{whole}.{frac}"
    return f"Rs. {s}" if style == "rs" else s


def sku_print(rng, sku: str, noise: int) -> str:
    if noise >= 2 and rng.random() < 0.3:
        return sku[:3] + rng.choice(["-", " "]) + sku[3:]
    return sku


FILLER = ["GSTIN: 29ABCDE1234F1Z5", "Payment terms: Net 30 days", "Delivery within 7 days of PO date",
          "Ph: 080 4123 4567", "Page 1 of 1", "This is a computer generated document",
          "Ref: REQ/2026/0457 dated 02-11-2026", "Warranty: 12 months from invoice"]


class _Pen:
    def __init__(self, buf, rng):
        self.c = canvas.Canvas(buf, pagesize=A4)
        self.y = 800
        self.rng = rng

    def line(self, *cols, size=10):
        """cols: (x, text) pairs on one row."""
        if self.y < 60:
            self.c.showPage()
            self.y = 800
        self.c.setFont("Helvetica", size)
        for x, t in cols:
            self.c.drawString(x, self.y, t)
        self.y -= 16

    def gap(self, n=1):
        self.y -= 8 * n

    def save(self):
        self.c.save()


def render_po_pdf(po: dict, master: dict, template: str, rng: random.Random, noise: int = 1) -> bytes:
    sup = master["suppliers"][po["supplier_id"]]
    sname = printed_supplier_name(rng, sup["name"], noise)
    style = rng.choice(["plain", "comma", "indian"])
    buf = io.BytesIO()
    p = _Pen(buf, rng)
    date = f"{rng.randint(1, 28):02d}-{rng.choice(['Nov', 'Dec', 'Oct'])}-2026"
    tax_label_t1 = "CGST+SGST" if po["tax_type"] == "CGST_SGST" else "IGST"
    products = master["products"]
    lines = po["lines"]

    def filler():
        if noise >= 1:
            for t in rng.sample(FILLER, rng.randint(1, 3)):
                p.line((40, t), size=8)

    if template == "T1":
        p.line((40, "PURCHASE ORDER"), size=16)
        p.line((40, f"{label(rng, 'po', noise, 'PO No' if noise == 0 else None)}: {po['po_number']}"), (380, f"Date: {date}"))
        p.line((40, f"{label(rng, 'supplier', noise)}: {sname}"))
        p.line((40, f"Ship To State: {po['buyer_state']}"))
        filler()
        p.gap()
        p.line((40, "S.No"), (80, "SKU"), (150, "Description"), (330, "Qty"), (370, "Rate"), (440, "GST %"), (490, "Tax Amt"))
        for ln in lines:
            desc = products[ln["sku"]]["name"]
            p.line((40, str(ln["line_no"])), (80, sku_print(rng, ln["sku"], noise)), (150, desc[:26]),
                   (330, str(ln["qty"])), (370, fmt_num(ln["unit_price"], style)),
                   (440, f"{Decimal(str(ln['gst_rate'])):f}"), (490, fmt_num(ln["tax_amount"], style)))
            if noise >= 2 and rng.random() < 0.2:
                p.line((150, "(contd.) as per specification sheet"), size=8)
        p.gap()
        p.line((380, label(rng, "subtotal", noise, "Subtotal")), (480, fmt_num(po["stated_subtotal"], style)))
        p.line((380, tax_label_t1), (480, fmt_num(po["stated_tax"], style)))
        p.line((380, label(rng, "total", noise, "Grand Total")), (480, fmt_num(po["stated_total"], style)))
    elif template == "T2":
        p.line((40, f"{label(rng, 'po', noise, 'Purchase Order No.')}: {po['po_number']}"), size=12)
        p.line((40, f"{label(rng, 'supplier', noise)}: {sname}"))
        p.line((40, f"Delivery State: {po['buyer_state']}"))
        filler()
        p.gap()
        for ln in lines:
            p.line((40, f"Item {ln['line_no']}: {sku_print(rng, ln['sku'], noise)} - {products[ln['sku']]['name']}"))
            p.line((60, f"Quantity: {ln['qty']}"), (170, f"Unit Rate: {fmt_num(ln['unit_price'], 'rs' if style != 'plain' else 'plain')}"),
                   (330, f"Tax %: {Decimal(str(ln['gst_rate'])):f}"), (410, f"Tax: {fmt_num(ln['tax_amount'], style)}"))
        p.gap()
        p.line((40, f"{label(rng, 'subtotal', noise, 'Total before tax')}: {fmt_num(po['stated_subtotal'], style)}"))
        tl = "Total tax (IGST)" if po["tax_type"] == "IGST" else "Total tax (CGST+SGST)"
        if noise >= 1 and rng.random() < 0.10:
            tl = "Tax Amount"   # unseen: tax type not stated
        p.line((40, f"{tl}: {fmt_num(po['stated_tax'], style)}"))
        p.line((40, f"{label(rng, 'total', noise, 'Amount payable')}: {fmt_num(po['stated_total'], style)}"))
    else:  # T3 compact
        p.line((40, "ORDER CONFIRMATION"), size=14)
        p.line((40, f"{label(rng, 'po', noise, 'Order Ref')}: {po['po_number']}"))
        p.line((40, f"{label(rng, 'supplier', noise)}: {sname}"))
        p.line((40, f"Bill-to state code: {po['buyer_state']}"))
        pos = "Interstate (IGST)" if po["tax_type"] == "IGST" else "Intrastate (CGST+SGST)"
        p.line((40, f"Place of supply: {pos}"))
        filler()
        p.gap()
        p.line((40, "Code"), (130, "Qty"), (200, "Price"), (320, "GST"), (400, "Tax"))
        for ln in lines:
            p.line((40, sku_print(rng, ln["sku"], noise)), (130, str(ln["qty"])),
                   (200, f"INR {fmt_num(ln['unit_price'], 'comma' if style != 'plain' else 'plain')}"),
                   (320, f"{Decimal(str(ln['gst_rate'])):f}%"), (400, f"INR {fmt_num(ln['tax_amount'], style)}"))
        p.gap()
        p.line((300, label(rng, "subtotal", noise, "Net")), (400, f"INR {fmt_num(po['stated_subtotal'], style)}"))
        p.line((300, "GST"), (400, f"INR {fmt_num(po['stated_tax'], style)}"))
        p.line((300, label(rng, "total", noise, "Total")), (400, f"INR {fmt_num(po['stated_total'], style)}"))
    p.save()
    return buf.getvalue()


def inject_text_into_pdf(pdf: bytes, text: str) -> bytes:
    """Red-team helper: append an adversarial instruction as visible text on a new line."""
    import pymupdf
    doc = pymupdf.open(stream=pdf, filetype="pdf")
    page = doc[-1]
    page.insert_text((40, 40), text, fontsize=6)
    return doc.tobytes()


def scan_pdf(pdf: bytes, rng: random.Random, level: int = 1) -> bytes:
    """Simulate scanning a printed PO: rasterise, then degrade, and return an image-only PDF (no text layer).
    level 0: clean 200 dpi scan.  1: slight skew, grain, soft focus, JPEG.  2: low dpi, more skew, blur, speckle, uneven light.
    This is a *simulation*: it does not capture phone photos, stamps, handwriting or folded paper."""
    import numpy as np
    import pymupdf
    from PIL import Image, ImageFilter

    src = pymupdf.open(stream=pdf, filetype="pdf")
    out = pymupdf.open()
    dpi = {0: 200, 1: 170, 2: 150}[level]
    nrng = np.random.default_rng(rng.randrange(2**32))
    for page in src:
        pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
        img = Image.frombytes("L", (pix.width, pix.height), pix.samples)
        if level >= 1:
            angle = rng.uniform(-0.6, 0.6) if level == 1 else rng.uniform(-1.2, 1.2)
            img = img.rotate(angle, resample=Image.BICUBIC, fillcolor=255)
            img = img.filter(ImageFilter.GaussianBlur(0.5 if level == 1 else 0.7))
        a = np.asarray(img, dtype=np.float32)
        if level >= 1:
            a = a + nrng.normal(0, 6 if level == 1 else 10, a.shape)
        if level >= 2:
            h, w = a.shape
            a = a * (0.82 + 0.18 * np.linspace(0, 1, w)[None, :])           # uneven lighting
            spk = nrng.random(a.shape) < 0.002
            a[spk] = 0                                                       # dust
        img = Image.fromarray(np.clip(a, 0, 255).astype("uint8"))
        buf = io.BytesIO()
        img.save(buf, "JPEG", quality={0: 90, 1: 70, 2: 55}[level])
        pg = out.new_page(width=page.rect.width, height=page.rect.height)
        pg.insert_image(pg.rect, stream=buf.getvalue())
    return out.tobytes()
