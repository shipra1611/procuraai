"use client";
import { useState } from "react";
import { api } from "@/lib/api";
import { Badge, Button, Card, ErrorNote, Input } from "@/components/ui";

export default function Copilot() {
  const [q, setQ] = useState(""); const [res, setRes] = useState<any>(null); const [err, setErr] = useState<string | null>(null); const [busy, setBusy] = useState(false);
  async function ask(e: React.FormEvent) { e.preventDefault(); setBusy(true); setErr(null); setRes(null);
    try { setRes(await api("/v1/copilot", { method: "POST", body: JSON.stringify({ question: q }) })); } catch (e: any) { setErr(e.message); } finally { setBusy(false); } }
  return (
    <div className="space-y-4"><h1 className="text-xl font-semibold">Copilot</h1>
      <p className="max-w-2xl text-sm text-slate-600">Read-only by default. It calls the same typed tools as the API, shows every tool call, and cannot approve or execute anything.</p>
      <Card><form onSubmit={ask} className="flex gap-2"><Input value={q} onChange={(e) => setQ(e.target.value)} placeholder="Which POs are pending approval and why were they flagged?" required /><Button disabled={busy}>{busy ? "Thinking…" : "Ask"}</Button></form></Card>
      <ErrorNote error={err} />
      {res && <><Card title="Answer" actions={<Badge tone={res.status === "completed" ? "green" : "amber"}>{res.status}</Badge>}><p className="whitespace-pre-wrap text-sm">{res.answer}</p></Card>
        <Card title="Tool calls">{res.tool_log.length === 0 ? <p className="text-sm text-slate-500">No tools used.</p> : <ol className="space-y-2 text-sm">{res.tool_log.map((t: any, i: number) => (
          <li key={i}><span className="font-mono">{t.tool}</span> <span className="text-slate-500">{JSON.stringify(t.arguments)}</span>{t.error && <Badge tone="red">{t.error}</Badge>}</li>))}</ol>}</Card></>}
    </div>
  );
}
