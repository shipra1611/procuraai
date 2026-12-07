export const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

export type Session = { token: string; org: string; email: string; role: string };

export function getSession(): Session | null {
  if (typeof window === "undefined") return null;
  try { return JSON.parse(localStorage.getItem("procura.session") ?? "null"); } catch { return null; }
}
export function setSession(s: Session | null) {
  if (s) localStorage.setItem("procura.session", JSON.stringify(s)); else localStorage.removeItem("procura.session");
}

export class ApiError extends Error {
  constructor(public status: number, message: string) { super(message); }
}

export async function api<T = any>(path: string, init: RequestInit = {}): Promise<T> {
  const s = getSession();
  const headers: Record<string, string> = { ...(init.headers as Record<string, string>) };
  if (s) headers["Authorization"] = `Bearer ${s.token}`;
  if (init.body && !(init.body instanceof FormData)) headers["Content-Type"] = "application/json";
  const r = await fetch(`${API}${path}`, { ...init, headers });
  if (r.status === 401 && s) { setSession(null); window.location.href = "/login"; }
  if (!r.ok) {
    let msg = r.statusText;
    try { const j = await r.json(); msg = typeof j.detail === "string" ? j.detail : JSON.stringify(j.detail); } catch {}
    throw new ApiError(r.status, msg);
  }
  return r.status === 204 ? (undefined as T) : r.json();
}

export const ROLE_RANK: Record<string, number> = { viewer: 1, buyer: 2, approver: 3, admin: 4 };
export const can = (role: string | undefined, min: string) => (ROLE_RANK[role ?? ""] ?? 0) >= ROLE_RANK[min];

export type Finding = { code: string; severity: "error" | "warning"; message: string; line_no?: number | null; expected?: string | null; actual?: string | null };
export type PO = { id: string; po_number: string; supplier_id: string; state: string; stated_total: string; latest_validation?: { passed: boolean; findings: Finding[] } | null };
