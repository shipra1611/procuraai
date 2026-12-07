"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api, can, getSession } from "@/lib/api";
import { Badge, Card, ErrorNote, stateTone, Table } from "@/components/ui";
import { C, HBars, Legend, StackRow, Tile, WeeklyBars, inr, pct } from "@/components/charts";

const ACR = new Set(["GST", "MOV", "MOQ", "MRP"]);
const label = (c: string) => c.split("_").map((w, i) => ACR.has(w) ? w : i === 0 ? w[0] + w.slice(1).toLowerCase() : w.toLowerCase()).join(" ");

export default function Dashboard() {
  const [d, setD] = useState<any>(null); const [err, setErr] = useState<string | null>(null);
  const role = getSession()?.role;
  useEffect(() => { api("/v1/dashboard").then(setD).catch((e) => setErr(e.message)); }, []);
  if (err) return <ErrorNote error={err} />;
  if (!d) return <p className="text-sm text-slate-500">Loading…</p>;

  const { totals, states, quality: q, findings, trend, suppliers, approvals: ap, extraction, erp, shadow } = d;
  const ex = (scanned: boolean) => {
    const rows = extraction.filter((r: any) => r.scanned === scanned);
    const n = rows.reduce((s: number, r: any) => s + r.n, 0);
    const route = (k: string) => rows.filter((r: any) => r.route === k).reduce((s: number, r: any) => s + r.n, 0);
    const conf = n ? rows.reduce((s: number, r: any) => s + r.mean_confidence * r.n, 0) / n : 0;
    const corrected = rows.reduce((s: number, r: any) => s + r.corrected, 0);
    return { n, auto: route("auto"), review: route("review"), reject: route("reject"), conf, corrected };
  };
  const text = ex(false), scan = ex(true);
  const errorsTotal = q.flagged.n;

  return (
    <div className="space-y-6">
      <div className="flex items-end justify-between"><h1 className="text-xl font-semibold">Dashboard</h1>
        <span className="text-xs text-slate-500">Demo data is synthetic</span></div>

      <div className="grid gap-4 md:grid-cols-3 xl:grid-cols-6">
        <Tile label="Purchase orders" value={totals.pos.toLocaleString()} sub={`${inr(totals.value)} total value`} />
        <Tile label="Approved spend" value={inr(totals.approved_value)} sub={`${(states.COMPLETED ?? 0).toLocaleString()} executed in ERP`} />
        <Tile label="Stopped before approval" value={inr(totals.prevented_value)} sub={`flagged POs that were rejected`} tone="good" />
        <Tile label="Approved despite errors" value={inr(totals.override_risk_value)} sub={`override rate ${pct(q.override_rate)} of decided`} tone="bad" />
        <Tile label="Clean on first pass" value={pct(q.first_pass_rate)} sub={`${errorsTotal.toLocaleString()} POs had errors`} />
        <Tile label="Median time to decide" value={`${ap.median_hours} h`} sub={`${ap.pending} waiting · oldest ${Math.round(ap.oldest_pending_hours / 24)} d`} />
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-5">
        <div className="lg:col-span-3"><Card title="Purchase orders per week">
          <Legend items={[{ label: "Approved", color: C.blue }, { label: "Rejected", color: C.orange }, { label: "Still open", color: C.grey }]} />
          <WeeklyBars data={trend} />
        </Card></div>
        <div className="lg:col-span-2"><Card title="What validation caught, and what people did about it">
          <Legend items={[{ label: "Approved", color: C.blue }, { label: "Rejected", color: C.orange }, { label: "Open", color: C.grey }]} />
          <StackRow label="Clean POs" total={q.clean.n} parts={[{ v: q.clean.approved, color: C.blue, name: "Approved" }, { v: q.clean.rejected, color: C.orange, name: "Rejected" }, { v: q.clean.open, color: C.grey, name: "Open" }]} />
          <StackRow label="POs with validation errors" total={q.flagged.n} parts={[{ v: q.flagged.approved_override, color: C.blue, name: "Approved with override" }, { v: q.flagged.rejected, color: C.orange, name: "Rejected" }, { v: q.flagged.open, color: C.grey, name: "Open" }]} />
          <p className="mt-2 text-xs text-slate-500">Overrides need a written reason and a different approver than the requester. Every override is in the audit log.</p>
        </Card></div>
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-2">
        <Card title="Which rules fire most (POs affected)">
          <HBars rows={findings.map((f: any) => ({ label: label(f.code), value: f.pos }))} />
        </Card>
        <Card title="Suppliers with the most flagged POs">
          <Table head={["Supplier", "POs", "Flagged", "Approved spend", "Most common issue"]}>
            {suppliers.slice(0, 8).map((s: any) => (
              <tr key={s.id}><td className="px-2 py-2 font-medium">{s.name}</td><td className="px-2 py-2 tabular-nums">{s.pos}</td>
                <td className="px-2 py-2"><div className="flex items-center gap-2"><div className="h-2 w-16 rounded bg-slate-100"><div className="h-2 rounded" style={{ width: `${(s.flagged / s.pos) * 100}%`, background: C.orange }} /></div>
                  <span className="tabular-nums text-xs">{Math.round((s.flagged / s.pos) * 100)}%</span></div></td>
                <td className="px-2 py-2 tabular-nums">{inr(s.approved_value)}</td>
                <td className="px-2 py-2 text-xs text-slate-600">{s.top_issue ? label(s.top_issue) : "–"}</td></tr>))}
          </Table>
        </Card>
      </div>

      <div className="grid items-start gap-4 lg:grid-cols-3">
        <Card title="Document intake: text vs scanned">
          <Table head={["", "Text PDFs", "Scans (OCR)"]}>
            <tr><td className="px-2 py-1.5">Documents</td><td className="tabular-nums">{text.n}</td><td className="tabular-nums">{scan.n}</td></tr>
            <tr><td className="px-2 py-1.5">Mean confidence</td><td className="tabular-nums">{text.n ? pct(text.conf) : "–"}</td><td className="tabular-nums">{scan.n ? pct(scan.conf) : "–"}</td></tr>
            <tr><td className="px-2 py-1.5">Auto / review / reject</td><td className="tabular-nums">{text.auto} / {text.review} / {text.reject}</td><td className="tabular-nums">{scan.auto} / {scan.review} / {scan.reject}</td></tr>
            <tr><td className="px-2 py-1.5">Corrected by a person</td><td className="tabular-nums">{text.corrected}</td><td className="tabular-nums">{scan.corrected}</td></tr>
          </Table>
          <p className="mt-2 text-xs text-slate-500">Scans are read by OCR and scored by a calibrator trained on scans; a person confirms every extraction.</p>
        </Card>
        <Card title="Approvals">
          <div className="mb-3 text-sm text-slate-600">{ap.decided.toLocaleString()} decided · {ap.pending} waiting
            {can(role, "approver") && ap.pending > 0 && <> · <Link href="/approvals" className="underline">open queue</Link></>}</div>
          <HBars color={C.violet} rows={ap.by_approver.map((a: any) => ({ label: a.name, value: a.approved + a.rejected, note: `${a.approved} approved, ${a.rejected} rejected` }))} />
          <p className="mt-2 text-xs text-slate-500">Bar = decisions made. Hover for approved / rejected.</p>
        </Card>
        <Card title="Delivery and trust">
          <div className="space-y-2 text-sm">
            <div className="flex justify-between"><span>Delivered to ERP</span><b className="tabular-nums">{erp.sent}</b></div>
            <div className="flex justify-between"><span>Waiting in outbox</span><b className="tabular-nums">{erp.pending}</b></div>
            <div className="flex justify-between"><span>Retried before success</span><b className="tabular-nums">{erp.retried}</b></div>
            <div className="flex justify-between"><span>Dead-lettered (needs a person)</span><b className={`tabular-nums ${erp.dead ? "text-red-700" : ""}`}>{erp.dead}</b></div>
            <hr className="my-2" />
            <div className="flex justify-between"><span>Shadow-mode agreement</span><b className="tabular-nums">{pct(shadow.agreement)}</b></div>
            <div className="text-xs text-slate-500">{shadow.n} human decisions compared with the system. <Link href="/shadow" className="underline">Details</Link></div>
          </div>
        </Card>
      </div>

      <Card title="Workflow states">
        <div className="flex flex-wrap gap-2">{Object.entries(states).map(([s, n]) => <Badge key={s} tone={stateTone(s) as any}>{s} · {n as number}</Badge>)}</div>
      </Card>
    </div>
  );
}
