"use client";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Badge, Card, ErrorNote, Table } from "@/components/ui";

export default function Shadow() {
  const [r, setR] = useState<any>(null); const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api("/v1/shadow/report").then(setR).catch((e) => setErr(e.message)); }, []);
  const c = r?.confusion ?? {};
  return (
    <div className="space-y-4"><h1 className="text-xl font-semibold">Shadow mode</h1><ErrorNote error={err} />
      <p className="max-w-2xl text-sm text-slate-600">Run ProcuraAI alongside the existing process. People keep deciding; the system records what it would have done. Rollout moves forward when disagreements are understood.</p>
      {r && <><div className="grid gap-4 md:grid-cols-4">
        <Card title="Decisions compared"><div className="text-3xl font-bold">{r.n}</div></Card>
        <Card title="Agreement"><div className="text-3xl font-bold">{r.agreement_rate != null ? `${Math.round(r.agreement_rate * 100)}%` : "–"}</div></Card>
        <Card title="Humans caught, system would pass"><div className="text-3xl font-bold text-red-700">{r.missed_by_system}</div></Card>
        <Card title="System would block, humans approved"><div className="text-3xl font-bold text-amber-700">{r.over_flagged_by_system}</div></Card></div>
        <Card title="Confusion matrix"><Table head={["", "System: approve", "System: reject"]}>
          <tr><td className="px-2 py-2 font-medium">Human: approve</td><td className="px-2 py-2">{c.human_approve__system_approve}</td><td className="px-2 py-2">{c.human_approve__system_reject}</td></tr>
          <tr><td className="px-2 py-2 font-medium">Human: reject</td><td className="px-2 py-2">{c.human_reject__system_approve}</td><td className="px-2 py-2">{c.human_reject__system_reject}</td></tr></Table></Card>
        <Card title="Disagreements to review">{r.disagreements.length === 0 ? <p className="text-sm text-slate-500">None.</p> : (
          <Table head={["PO", "Human", "System", "Findings", "Note"]}>{r.disagreements.map((d: any) => (<tr key={d.po_number}><td className="px-2 py-2 font-medium">{d.po_number}</td>
            <td className="px-2 py-2">{d.human}</td><td className="px-2 py-2">{d.system}</td><td className="px-2 py-2">{d.codes.map((x: string) => <Badge key={x} tone="red">{x}</Badge>)}</td>
            <td className="px-2 py-2 text-slate-500">{d.note ?? ""}</td></tr>))}</Table>)}</Card></>}
    </div>
  );
}
