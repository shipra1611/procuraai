"use client";
import Link from "next/link";
import { usePathname, useRouter } from "next/navigation";
import { useEffect, useState } from "react";
import { Session, can, getSession, setSession } from "@/lib/api";

const NAV = [
  { href: "/", label: "Dashboard", min: "viewer" }, { href: "/pos", label: "Purchase orders", min: "viewer" },
  { href: "/upload", label: "Upload PO", min: "buyer" }, { href: "/approvals", label: "Approvals", min: "approver" },
  { href: "/contracts", label: "Contracts", min: "viewer" }, { href: "/shadow", label: "Shadow mode", min: "viewer" },
  { href: "/copilot", label: "Copilot", min: "viewer" },
];

export default function Shell({ children }: { children: React.ReactNode }) {
  const path = usePathname(); const router = useRouter();
  const [s, setS] = useState<Session | null | undefined>(undefined);
  useEffect(() => { const x = getSession(); setS(x); if (!x && path !== "/login") router.replace("/login"); }, [path, router]);
  if (path === "/login") return <>{children}</>;
  if (!s) return <p className="p-8 text-sm text-slate-500">Loading…</p>;
  return (
    <div className="flex min-h-screen">
      <aside className="w-56 shrink-0 border-r border-slate-200 bg-white p-4">
        <div className="mb-6"><div className="text-lg font-bold">ProcuraAI</div>
          <div className="text-xs text-slate-500">From procurement data to intelligent operations</div></div>
        <nav className="space-y-1">
          {NAV.filter((n) => can(s.role, n.min)).map((n) => (
            <Link key={n.href} href={n.href}
              className={`block rounded-md px-3 py-2 text-sm ${path === n.href ? "bg-slate-900 text-white" : "text-slate-700 hover:bg-slate-100"}`}>{n.label}</Link>))}
        </nav>
        <div className="mt-8 border-t border-slate-100 pt-4 text-xs text-slate-500">
          <div className="truncate">{s.email}</div><div>role: {s.role}</div>
          <button className="mt-2 text-slate-700 underline" onClick={() => { setSession(null); router.replace("/login"); }}>Sign out</button>
        </div>
      </aside>
      <main className="min-w-0 flex-1 p-6">{children}</main>
    </div>
  );
}
