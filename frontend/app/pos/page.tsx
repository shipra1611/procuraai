"use client";
import Link from "next/link";
import { useEffect, useState } from "react";
import { PO, api } from "@/lib/api";
import { Badge, Card, ErrorNote, Table, stateTone } from "@/components/ui";

const STATES = ["", "DRAFT", "VALIDATED", "PENDING_APPROVAL", "APPROVED", "EXECUTING", "COMPLETED", "REJECTED", "FAILED", "CANCELLED"];

export default function POs() {
  const [state, setState] = useState(""); const [rows, setRows] = useState<PO[] | null>(null); const [err, setErr] = useState<string | null>(null);
  useEffect(() => { setRows(null); api<PO[]>(`/v1/purchase-orders${state ? `?state=${state}` : ""}`).then(setRows).catch((e) => setErr(e.message)); }, [state]);
  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between"><h1 className="text-xl font-semibold">Purchase orders</h1>
        <select value={state} onChange={(e) => setState(e.target.value)} className="rounded-md border border-slate-300 px-2 py-1 text-sm">
          {STATES.map((s) => <option key={s} value={s}>{s || "All states"}</option>)}</select></div>
      <ErrorNote error={err} />
      <Card>{rows === null ? <p className="text-sm text-slate-500">Loading…</p> : rows.length === 0 ? <p className="text-sm text-slate-500">Nothing here.</p> : (
        <Table head={["PO number", "State", "Total", ""]}>
          {rows.map((p) => (<tr key={p.id}><td className="px-2 py-2 font-medium">{p.po_number}</td>
            <td className="px-2 py-2"><Badge tone={stateTone(p.state) as any}>{p.state}</Badge></td>
            <td className="px-2 py-2 tabular-nums">₹ {Number(p.stated_total).toLocaleString("en-IN", { minimumFractionDigits: 2 })}</td>
            <td className="px-2 py-2 text-right"><Link className="underline" href={`/pos/${p.id}`}>Open</Link></td></tr>))}
        </Table>)}</Card>
    </div>
  );
}
