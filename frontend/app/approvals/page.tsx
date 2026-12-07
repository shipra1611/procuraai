"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { api } from "@/lib/api";
import { Badge, Card, ErrorNote, Table } from "@/components/ui";

export default function Approvals() {
  const [rows, setRows] = useState<any[] | null>(null); const [err, setErr] = useState<string | null>(null);
  useEffect(() => { api("/v1/approvals/pending").then(setRows).catch((e) => setErr(e.message)); }, []);
  return (
    <div className="space-y-4"><h1 className="text-xl font-semibold">Approval centre</h1><ErrorNote error={err} />
      <Card>{rows === null ? <p className="text-sm text-slate-500">Loading…</p> : rows.length === 0 ? <p className="text-sm text-slate-500">No POs are waiting for you.</p> : (
        <Table head={["PO", "Total", "Blocking findings", "Requested", ""]}>
          {rows.map((r) => (<tr key={r.po_id}><td className="px-2 py-2 font-medium">{r.po_number}</td>
            <td className="px-2 py-2 tabular-nums">₹ {Number(r.total).toLocaleString("en-IN")}</td>
            <td className="px-2 py-2">{r.error_count === 0 ? <Badge tone="green">clean</Badge> : r.codes.map((c: string) => <Badge key={c} tone="red">{c}</Badge>)}</td>
            <td className="px-2 py-2 text-xs text-slate-500">{new Date(r.requested_at).toLocaleString()}</td>
            <td className="px-2 py-2 text-right"><Link className="underline" href={`/pos/${r.po_id}`}>Review</Link></td></tr>))}</Table>)}</Card>
      <p className="text-xs text-slate-500">You cannot approve a request you submitted yourself (four-eyes rule). Approving a PO with blocking findings requires a reason.</p>
    </div>
  );
}
