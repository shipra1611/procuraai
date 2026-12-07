"use client";
import { useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Badge, Button, Card, ErrorNote, Input } from "@/components/ui";

type Line = { line_no: number; sku: string; qty: string; unit_price: string; gst_rate: string; tax_amount: string };

export default function Upload() {
  const router = useRouter();
  const [suppliers, setSuppliers] = useState<any[]>([]); const [ex, setEx] = useState<any>(null);
  const [form, setForm] = useState<any>(null); const [err, setErr] = useState<string | null>(null); const [busy, setBusy] = useState(false);
  useEffect(() => { api("/v1/suppliers").then(setSuppliers).catch(() => {}); }, []);

  async function onFile(f: File) {
    setBusy(true); setErr(null); setEx(null); setForm(null);
    try {
      const fd = new FormData(); fd.append("file", f);
      const r = await api("/v1/extractions", { method: "POST", body: fd });
      setEx(r);
      const p = r.po;
      setForm({ po_number: p.po_number ?? "", supplier_id: r.supplier?.id ?? "", buyer_state: p.buyer_state ?? "",
        tax_type: p.tax_type ?? "CGST_SGST", stated_subtotal: p.subtotal ?? "", stated_tax: p.tax ?? "", stated_total: p.total ?? "",
        lines: (p.lines ?? []).map((l: any, i: number) => ({ line_no: l.line_no ?? i + 1, sku: l.sku ?? "", qty: String(l.qty ?? ""),
          unit_price: String(l.unit_price ?? ""), gst_rate: String(l.gst_rate ?? ""), tax_amount: String(l.tax_amount ?? "") })) });
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  const set = (k: string, v: any) => setForm((f: any) => ({ ...f, [k]: v }));
  const setLine = (i: number, k: keyof Line, v: string) => setForm((f: any) => ({ ...f, lines: f.lines.map((l: Line, j: number) => (j === i ? { ...l, [k]: v } : l)) }));

  async function confirm() {
    setBusy(true); setErr(null);
    try {
      const body = { ...form, lines: form.lines.map((l: Line) => ({ ...l, qty: Number(l.qty) })) };
      const po = await api(`/v1/extractions/${ex.id}/confirm`, { method: "POST", body: JSON.stringify(body) });
      router.push(`/pos/${po.id}`);
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  const tone = ex?.route === "auto" ? "green" : ex?.route === "review" ? "amber" : "red";
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Upload a purchase order</h1>
      <Card><input type="file" accept="application/pdf" disabled={busy} onChange={(e) => e.target.files?.[0] && onFile(e.target.files[0])} className="text-sm" />
        <p className="mt-2 text-xs text-slate-500">Text or scanned PDFs (scans are read by OCR). The document is parsed, scored for confidence, and always confirmed by a person before a PO is created.</p></Card>
      <ErrorNote error={err} />
      {ex && form && (<>
        <Card title="Extraction result" actions={<><Badge tone={tone as any}>route: {ex.route}</Badge><Badge>{Math.round(ex.confidence * 100)}% confidence</Badge><Badge>{ex.extractor}</Badge></>}>
          {ex.extractor.includes("ocr") && <p className="mb-3 rounded-md bg-blue-50 p-2 text-sm text-blue-800">This looks like a scanned document. It was read by OCR, which can misread digits: check amounts and SKUs against the image.</p>}
          {ex.route !== "auto" && <p className="mb-3 rounded-md bg-amber-50 p-2 text-sm text-amber-800">Needs review: check each field against the PDF before confirming.</p>}
          {ex.po.warnings?.length > 0 && <p className="mb-3 text-xs text-slate-500">Parser notes: {ex.po.warnings.join("; ")}</p>}
          <div className="grid gap-3 md:grid-cols-3">
            <label className="text-sm">PO number<Input value={form.po_number} onChange={(e) => set("po_number", e.target.value)} /></label>
            <label className="text-sm">Supplier{ex.po.supplier_name && <span className="text-xs text-slate-500"> (read as “{ex.po.supplier_name}”)</span>}
              <select value={form.supplier_id} onChange={(e) => set("supplier_id", e.target.value)} className="w-full rounded-md border border-slate-300 px-2 py-1.5 text-sm">
                <option value="">Select…</option>{suppliers.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select></label>
            <label className="text-sm">Buyer state<Input value={form.buyer_state} onChange={(e) => set("buyer_state", e.target.value)} /></label>
            <label className="text-sm">Tax type<select value={form.tax_type} onChange={(e) => set("tax_type", e.target.value)} className="w-full rounded-md border border-slate-300 px-2 py-1.5 text-sm"><option>CGST_SGST</option><option>IGST</option></select></label>
            <label className="text-sm">Subtotal<Input value={form.stated_subtotal} onChange={(e) => set("stated_subtotal", e.target.value)} /></label>
            <label className="text-sm">Tax<Input value={form.stated_tax} onChange={(e) => set("stated_tax", e.target.value)} /></label>
            <label className="text-sm">Total<Input value={form.stated_total} onChange={(e) => set("stated_total", e.target.value)} /></label>
          </div>
          <table className="mt-4 w-full text-sm"><thead><tr className="text-left text-xs uppercase text-slate-500"><th>#</th><th>SKU</th><th>Qty</th><th>Unit price</th><th>GST %</th><th>Tax</th></tr></thead>
            <tbody>{form.lines.map((l: Line, i: number) => (<tr key={i}><td className="pr-2">{l.line_no}</td>
              {(["sku", "qty", "unit_price", "gst_rate", "tax_amount"] as (keyof Line)[]).map((k) => <td key={k} className="pr-2 py-1"><Input value={String(l[k])} onChange={(e) => setLine(i, k, e.target.value)} /></td>)}</tr>))}</tbody></table>
          <div className="mt-4"><Button disabled={busy || !form.supplier_id} onClick={confirm}>Confirm and create PO</Button></div>
        </Card></>)}
    </div>
  );
}
