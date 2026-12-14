"use client";
import { useCallback, useEffect, useState } from "react";
import { api, can, getSession } from "@/lib/api";
import { Badge, Button, Card, ErrorNote, Input } from "@/components/ui";

export default function Contracts() {
  const role = getSession()?.role;
  const [q, setQ] = useState(""); const [res, setRes] = useState<any>(null);
  const [suppliers, setSuppliers] = useState<any[]>([]); const [sup, setSup] = useState("");
  const [props, setProps] = useState<any[]>([]); const [msg, setMsg] = useState<string | null>(null); const [err, setErr] = useState<string | null>(null);
  const loadProps = useCallback(() => api("/v1/contract-proposals").then(setProps).catch(() => {}), []);
  useEffect(() => { api("/v1/suppliers").then(setSuppliers).catch(() => {}); loadProps(); }, [loadProps]);

  async function search(e: React.FormEvent) { e.preventDefault(); setErr(null);
    try { setRes(await api(`/v1/contracts/search?q=${encodeURIComponent(q)}`)); } catch (e: any) { setErr(e.message); } }
  async function upload(f: File) { setErr(null); setMsg(null);
    try { const fd = new FormData(); fd.append("supplier_id", sup); fd.append("file", f);
      const r = await api("/v1/contracts", { method: "POST", body: fd });
      setMsg(`Indexed ${r.chunks} sections. ${r.proposed_prices} price(s) proposed for approval (${r.unverified_prices} dropped: could not be verified against the contract, check the document).`); loadProps();
    } catch (e: any) { setErr(e.message); } }
  async function decide(id: string, what: "approve" | "reject") { setErr(null);
    try { const r = await api(`/v1/contract-proposals/${id}/${what}`, { method: "POST" }); setMsg(what === "approve" ? `Approved: ${r.applied} contract prices are now enforced.` : "Rejected."); loadProps(); }
    catch (e: any) { setErr(e.message); } }
  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Contracts</h1><ErrorNote error={err} />
      {msg && <p className="rounded-md bg-emerald-50 px-3 py-2 text-sm text-emerald-800">{msg}</p>}
      <Card title="Ask a question about a contract">
        <form onSubmit={search} className="flex gap-2"><Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="e.g. What are the payment terms for Tara Steel Works?" required /><Button>Search</Button></form>
        {res && <div className="mt-4 space-y-3">
          {res.filtered_supplier && <p className="text-xs text-slate-500">Scoped to the supplier detected in your question.</p>}
          {res.hits.length === 0 && <p className="text-sm text-slate-500">No matching clauses.</p>}
          {res.hits.map((h: any, i: number) => (<div key={h.chunk_id} className="rounded-md border border-slate-200 p-3">
            <div className="mb-1 flex items-center gap-2"><Badge tone={i === 0 ? "green" : "gray"}>{h.section}</Badge><span className="text-xs text-slate-400">cite: {h.chunk_id.slice(0, 8)}</span></div>
            <pre className="whitespace-pre-wrap font-sans text-sm">{h.text}</pre></div>))}
        </div>}
      </Card>
      {can(role, "buyer") && <Card title="Upload a contract (PDF or text)">
        <div className="flex items-center gap-2"><select value={sup} onChange={(e) => setSup(e.target.value)} className="rounded-md border border-slate-300 px-2 py-1.5 text-sm"><option value="">Supplier…</option>{suppliers.map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}</select>
          <input type="file" disabled={!sup} onChange={(e) => e.target.files?.[0] && upload(e.target.files[0])} className="text-sm" /></div>
        <p className="mt-2 text-xs text-slate-500">Prices found in the contract become <em>proposals</em>. They only affect validation after a different person approves them.</p></Card>}
      <Card title="Contract price proposals awaiting approval">
        {props.length === 0 ? <p className="text-sm text-slate-500">None pending.</p> : props.map((p) => (
          <div key={p.id} className="mb-3 rounded-md border border-slate-200 p-3"><div className="flex items-center justify-between">
            <div className="font-medium">{p.supplier} <span className="text-sm font-normal text-slate-500">· {p.prices.length} prices · {p.payment_terms ?? "no payment terms found"}</span></div>
            {can(role, "approver") && <div className="flex gap-2"><Button onClick={() => decide(p.id, "approve")}>Approve</Button><Button variant="ghost" onClick={() => decide(p.id, "reject")}>Reject</Button></div>}</div>
            <ul className="mt-2 grid gap-1 text-xs text-slate-600 md:grid-cols-2">{p.prices.slice(0, 6).map((x: any) => <li key={x.sku}><b>{x.sku}</b> ₹{x.price} <span className="text-slate-400">“{x.evidence}”</span></li>)}</ul></div>))}
      </Card>
    </div>
  );
}
