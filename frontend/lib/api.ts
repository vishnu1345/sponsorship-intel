// Browser-side helper for calling FastAPI through the same-origin Next.js proxy (/api/*).
// Auth lives only in HttpOnly cookies set by the backend; nothing is put in
// localStorage/sessionStorage. The readable si_csrf cookie is echoed as X-CSRF-Token
// on state-changing requests.

export const CSRF_COOKIE = "si_csrf";
export const CSRF_HEADER = "X-CSRF-Token";
const UNSAFE = new Set(["POST", "PUT", "PATCH", "DELETE"]);

export type FieldErrors = Record<string, string>;

export class ApiError extends Error {
  constructor(
    public status: number,
    message: string,
    /** Per-field messages from a FastAPI 422 response, keyed by body field name. */
    public fieldErrors: FieldErrors = {},
    /** Raw `detail` of the response when it is an object ({code, message, ...}); null otherwise. */
    public detail: Record<string, unknown> | null = null,
  ) {
    super(message);
  }
}

type ValidationIssue = { loc?: unknown[]; msg?: string };

export function fieldErrorsFrom422(detail: unknown): FieldErrors {
  const out: FieldErrors = {};
  if (!Array.isArray(detail)) return out;
  for (const issue of detail as ValidationIssue[]) {
    const loc = Array.isArray(issue.loc) ? issue.loc : [];
    const field = loc[0] === "body" ? loc[1] : loc[0];
    if (typeof field === "string" && !out[field]) {
      out[field] = (issue.msg ?? "Invalid value").replace(/^Value error, /, "");
    }
  }
  return out;
}

export function readCookie(name: string): string | null {
  if (typeof document === "undefined") return null;
  for (const part of document.cookie.split("; ")) {
    const eq = part.indexOf("=");
    if (eq > 0 && part.slice(0, eq) === name) return decodeURIComponent(part.slice(eq + 1));
  }
  return null;
}

function messageFor(status: number, detail: unknown): string {
  if (typeof detail === "string") return detail;
  if (status === 422) return "Please check the highlighted fields and try again.";
  if (status === 429) return "Too many attempts. Please wait a minute and try again.";
  return `Request failed (HTTP ${status}).`;
}

export async function apiFetch<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  const method = (init.method ?? "GET").toUpperCase();
  const headers = new Headers(init.headers);
  if (init.body !== undefined && !headers.has("Content-Type")) {
    headers.set("Content-Type", "application/json");
  }
  if (UNSAFE.has(method)) {
    const csrf = readCookie(CSRF_COOKIE);
    if (csrf) headers.set(CSRF_HEADER, csrf);
  }

  let res: Response;
  try {
    res = await fetch(`/api${path}`, { ...init, method, headers, credentials: "same-origin", cache: "no-store" });
  } catch {
    throw new ApiError(0, "Network error: could not reach the server.");
  }

  if (res.status === 204) return undefined as T;
  const body: unknown = await res.json().catch(() => null);
  if (!res.ok) {
    const detail = body && typeof body === "object" && "detail" in body ? (body as { detail: unknown }).detail : null;
    const obj = detail && typeof detail === "object" && !Array.isArray(detail) ? (detail as Record<string, unknown>) : null;
    const text = obj && typeof obj.message === "string" ? obj.message : messageFor(res.status, detail);
    throw new ApiError(res.status, text, res.status === 422 ? fieldErrorsFrom422(detail) : {}, obj);
  }
  return body as T;
}

export type User = { id: string; email: string; onboarding_completed: boolean; is_admin?: boolean };

export type Profile = {
  display_name: string;
  categories: string[];
  audience_size: number;
  ig_handle: string;
  onboarding_completed_at: string | null;
  created_at: string;
  updated_at: string;
  terms_version: string | null;
  terms_accepted_at: string | null;
  data_source: "self_reported";
  instagram_verified: false;
};

export type Category = { id: string; label: string };
export type LegalInfo = { terms_version: string; placeholder: boolean; terms_path: string; privacy_path: string };

/** Where an authenticated user belongs. */
export function homeFor(user: Pick<User, "onboarding_completed">): "/dashboard" | "/onboarding" {
  return user.onboarding_completed ? "/dashboard" : "/onboarding";
}
export type Note = { id: string; content: string; created_at: string; updated_at: string };

export const PASSWORD_MIN_LENGTH = 15;
export const PASSWORD_MAX_LENGTH = 1024;

export function validateEmail(email: string): string | null {
  if (!email.trim()) return "Email is required.";
  if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email.trim())) return "Enter a valid email address.";
  return null;
}
