"use client";
import { useState } from "react";
import { useRouter } from "next/navigation";
import { api, setSession } from "@/lib/api";
import { Button, Card, ErrorNote, Input } from "@/components/ui";

function decode(token: string) { try { return JSON.parse(atob(token.split(".")[1])); } catch { return {}; } }

export default function Login() {
  const router = useRouter();
  const [email, setEmail] = useState(""); const [password, setPassword] = useState("");
  const [org, setOrg] = useState(process.env.NEXT_PUBLIC_DEMO_ORG ?? "");
  const [err, setErr] = useState<string | null>(null); const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault(); setBusy(true); setErr(null);
    try {
      const r = await api<{ access_token: string }>("/v1/auth/login", { method: "POST", body: JSON.stringify({ email: email.trim(), password, org_id: org.trim() }) });
      setSession({ token: r.access_token, org: org.trim(), email: email.trim(), role: decode(r.access_token).role });
      router.replace("/");
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  return (
    <div className="mx-auto mt-24 max-w-sm">
      <Card title="Sign in to ProcuraAI">
        <form onSubmit={submit} className="space-y-3">
          <label className="block text-sm">Organization ID<Input value={org} onChange={(e) => setOrg(e.target.value)} required placeholder="uuid" /></label>
          <label className="block text-sm">Email<Input type="email" value={email} onChange={(e) => setEmail(e.target.value)} required /></label>
          <label className="block text-sm">Password<Input type="password" value={password} onChange={(e) => setPassword(e.target.value)} required /></label>
          <ErrorNote error={err} />
          <Button disabled={busy} className="w-full">{busy ? "Signing in…" : "Sign in"}</Button>
        </form>
      </Card>
    </div>
  );
}
