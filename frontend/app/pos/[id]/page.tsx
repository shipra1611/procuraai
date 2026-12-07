"use client";
import { useParams } from "next/navigation";
import { useCallback, useEffect, useState } from "react";
import { Finding, PO, api, can, getSession } from "@/lib/api";
import { Badge, Button, Card, ErrorNote, Input, Table, stateTone } from "@/components/ui";

export default function PODetail() {
  const { id } = useParams<{ id: string }>();
  const role = getSession()?.role;
  const [po, setPo] = useState<PO | null>(null); const [ex, setEx] = useState<any>(null);
  const [reason, setReason] = useState(""); const [err, setErr] = useState<string | null>(null); const [busy, setBusy] = useState(false);
  const load = useCallback(async () => {
    try { setPo(await api(`/v1/purchase-orders/${id}`)); setEx(await api(`/v1/purchase-orders/${id}/explain`)); }
    catch (e: any) { setErr(e.message); }
  }, [id]);
  useEffect(() => { load(); }, [load]);
  async function act(path: string, body?: any) {
    setBusy(true); setErr(null);
    try { await api(`/v1/purchase-orders/${id}/${path}`, { method: "POST", body: body ? JSON.stringify(body) : undefined }); await load(); }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  async function shadow(d: "approve" | "reject") {
    setBusy(true); setErr(null);
    try { const r = await api("/v1/shadow/decisions", { method: "POST", body: JSON.stringify({ po_id: id, human_decision: d }) });
      setErr(r.agrees ? "Recorded: the system's recommendation agrees." : `Recorded: the system recommended ${r.system_recommendation}.`); }
    catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  if (!po) return <ErrorNote error={err} />;
  const f: Finding[] = po.latest_validation?.findings ?? [];
  return (
    <div className="space-y-4">
      <div className="flex items-center gap-3"><h1 className="text-xl font-semibold">{po.po_number}</h1>
        <Badge tone={stateTone(po.state) as any}>{po.state}</Badge></div>
      <ErrorNote error={err} />
      <Card title="Actions">
        <div className="flex flex-wrap items-center gap-2">
          {can(role, "buyer") && ["DRAFT", "VALIDATED"].includes(po.state) && <Button disabled={busy} onClick={() => act("validate")}>Run validation</Button>}
          {can(role, "buyer") && po.state === "VALIDATED" && <Button disabled={busy} onClick={() => act("submit")}>Submit for approval</Button>}
          {can(role, "buyer") && ["DRAFT", "VALIDATED", "PENDING_APPROVAL"].includes(po.state) && <Button variant="ghost" disabled={busy} onClick={() => act("cancel")}>Cancel</Button>}
          {can(role, "approver") && po.state === "PENDING_APPROVAL" && (<>
            <Input className="max-w-xs" placeholder={po.latest_validation && !po.latest_validation.passed ? "Override reason (required)" : "Reason (optional)"} value={reason} onChange={(e) => setReason(e.target.value)} />
            <Button disabled={busy} onClick={() => act("approve", { reason })}>Approve</Button>
            <Button variant="danger" disabled={busy} onClick={() => act("reject", { reason })}>Reject</Button></>)}
        </div>
        {can(role, "buyer") && po.latest_validation && (
          <div className="mt-3 flex items-center gap-2 border-t border-slate-100 pt-3 text-sm text-slate-600">Shadow mode: record what a human decided
            <Button variant="ghost" disabled={busy} onClick={() => shadow("approve")}>Human: approve</Button>
            <Button variant="ghost" disabled={busy} onClick={() => shadow("reject")}>Human: reject</Button></div>)}
      </Card>
      <Card title={`Validation ${po.latest_validation ? (po.latest_validation.passed ? "· passed" : "· blocking findings") : ""}`}>
        {!po.latest_validation ? <p className="text-sm text-slate-500">Not validated yet.</p> : f.length === 0 ? <p className="text-sm text-emerald-700">No findings.</p> : (
          <Table head={["Code", "Severity", "Line", "Expected", "Actual", "Message"]}>
            {f.map((x, i) => (<tr key={i}><td className="px-2 py-2 font-mono text-xs">{x.code}</td>
              <td className="px-2 py-2"><Badge tone={x.severity === "error" ? "red" : "amber"}>{x.severity}</Badge></td>
              <td className="px-2 py-2">{x.line_no ?? "–"}</td><td className="px-2 py-2">{x.expected ?? "–"}</td><td className="px-2 py-2">{x.actual ?? "–"}</td>
              <td className="px-2 py-2">{x.message}</td></tr>))}</Table>)}
        <p className="mt-2 text-xs text-slate-500">Findings come from deterministic rules; no AI model can change them.</p>
      </Card>
      {ex && <Card title="Why is it in this state?">
        <p className="mb-3 text-sm">{ex.why}</p>
        <ol className="space-y-2 border-l border-slate-200 pl-4">{ex.timeline.map((t: any, i: number) => (
          <li key={i} className="text-sm"><span className="text-xs text-slate-500">{new Date(t.at).toLocaleString()} · {t.kind}</span><div>{t.summary}</div></li>))}</ol></Card>}
    </div>
  );
}
