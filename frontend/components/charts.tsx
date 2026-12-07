"use client";
import React, { useState } from "react";

// Categorical slots (validated reference palette, light mode). Text always uses slate text tokens, never these.
export const C = { blue: "#257de0", orange: "#f47230", aqua: "#00b894", yellow: "#f2a600", grey: "#cbd5e1", violet: "#6a4ce2" };

export const inr = (v: number) => v >= 1e7 ? `₹${(v / 1e7).toFixed(2)} Cr` : v >= 1e5 ? `₹${(v / 1e5).toFixed(1)} L` : `₹${Math.round(v).toLocaleString("en-IN")}`;
export const pct = (x: number | null | undefined) => (x == null ? "–" : `${Math.round(x * 100)}%`);

export function Legend({ items }: { items: { label: string; color: string }[] }) {
  return <div className="mb-2 flex flex-wrap gap-4 text-xs text-slate-600">{items.map((i) =>
    <span key={i.label} className="inline-flex items-center gap-1.5"><span className="inline-block h-2.5 w-2.5 rounded-sm" style={{ background: i.color }} />{i.label}</span>)}</div>;
}

export function Tile({ label, value, sub, tone }: { label: string; value: string; sub?: string; tone?: "bad" | "good" }) {
  return (
    <div className="rounded-lg border border-slate-200 bg-white p-4 shadow-sm">
      <div className="text-xs font-medium uppercase tracking-wide text-slate-500">{label}</div>
      <div className={`mt-1 text-2xl font-bold ${tone === "bad" ? "text-red-700" : tone === "good" ? "text-emerald-700" : "text-slate-900"}`}>{value}</div>
      {sub && <div className="mt-0.5 text-xs text-slate-500">{sub}</div>}
    </div>
  );
}

/** Weekly stacked columns: approved / rejected / still open. Hover shows exact numbers. */
export function WeeklyBars({ data }: { data: { week: string; approved: number; rejected: number; created: number; flagged: number }[] }) {
  const [hi, setHi] = useState<number | null>(null);
  const W = 640, H = 220, L = 34, B = 26, T = 10;
  const max = Math.max(5, ...data.map((d) => d.created));
  const step = Math.ceil(max / 4 / 5) * 5 || 5, top = step * 4;
  const bw = (W - L) / data.length;
  const y = (v: number) => T + (H - T - B) * (1 - v / top);
  const fmt = (s: string) => new Date(s).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
  return (
    <div className="relative">
      <svg viewBox={`0 0 ${W} ${H}`} className="w-full" role="img" aria-label="Purchase orders per week by outcome">
        {[0, 1, 2, 3, 4].map((i) => (
          <g key={i}><line x1={L} x2={W} y1={y(i * step)} y2={y(i * step)} stroke="#e2e8f0" strokeWidth={1} />
            <text x={L - 6} y={y(i * step) + 3} textAnchor="end" fontSize={10} fill="#64748b">{i * step}</text></g>))}
        {data.map((d, i) => {
          const open = Math.max(d.created - d.approved - d.rejected, 0);
          const x = L + i * bw + bw * 0.18, w = bw * 0.64;
          let acc = 0;
          const seg = (v: number, color: string, key: string) => { const y1 = y(acc + v), h = y(acc) - y1; acc += v;
            return h > 0 ? <rect key={key} x={x} y={y1 + 1} width={w} height={Math.max(h - 2, 0)} rx={2} fill={color} /> : null; };
          return (
            <g key={d.week} onMouseEnter={() => setHi(i)} onMouseLeave={() => setHi(null)}>
              <rect x={L + i * bw} y={T} width={bw} height={H - T - B} fill={hi === i ? "#f1f5f9" : "transparent"} />
              {seg(d.approved, C.blue, "a")}{seg(d.rejected, C.orange, "r")}{seg(open, C.grey, "o")}
              {(i % 2 === 0 || data.length < 8) && <text x={x + w / 2} y={H - 8} textAnchor="middle" fontSize={10} fill="#64748b">{fmt(d.week)}</text>}
            </g>);
        })}
      </svg>
      {hi != null && (
        <div className="pointer-events-none absolute right-2 top-2 rounded-md border border-slate-200 bg-white px-3 py-2 text-xs shadow">
          <div className="font-semibold text-slate-800">Week of {fmt(data[hi].week)}</div>
          <div className="text-slate-600">{data[hi].created} created · {data[hi].approved} approved · {data[hi].rejected} rejected</div>
          <div className="text-slate-600">{data[hi].flagged} had validation errors</div>
        </div>)}
    </div>
  );
}

/** One horizontal stacked bar with direct segment labels. */
export function StackRow({ label, parts, total }: { label: string; parts: { v: number; color: string; name: string }[]; total: number }) {
  return (
    <div className="mb-3">
      <div className="mb-1 flex justify-between text-sm"><span className="font-medium text-slate-800">{label}</span><span className="text-slate-500">{total.toLocaleString()} POs</span></div>
      <div className="flex h-7 w-full gap-0.5 overflow-hidden rounded-md" role="img" aria-label={`${label}: ` + parts.map((p) => `${p.name} ${p.v}`).join(", ")}>
        {parts.filter((p) => p.v > 0).map((p) => (
          <div key={p.name} title={`${p.name}: ${p.v}`} className="flex items-center justify-center text-[11px] font-medium text-white" style={{ background: p.color, width: `${(p.v / Math.max(total, 1)) * 100}%` }}>
            {p.v / Math.max(total, 1) > 0.08 ? p.v : ""}</div>))}
      </div>
    </div>
  );
}

/** Ranked horizontal bars (one hue, magnitude). */
export function HBars({ rows, color = C.blue, fmt = (n: number) => String(n) }: { rows: { label: string; value: number; note?: string }[]; color?: string; fmt?: (n: number) => string }) {
  const max = Math.max(1, ...rows.map((r) => r.value));
  return (
    <div className="space-y-1.5">
      {rows.map((r) => (
        <div key={r.label} className="grid grid-cols-[170px_1fr_52px] items-center gap-2 text-xs" title={r.note}>
          <span className="truncate text-slate-700">{r.label}</span>
          <div className="h-4 rounded-r-md bg-slate-100"><div className="h-4 rounded-r-md" style={{ width: `${(r.value / max) * 100}%`, background: color }} /></div>
          <span className="text-right tabular-nums text-slate-700">{fmt(r.value)}</span>
        </div>))}
    </div>
  );
}
