import type { ApiResponse } from "../types/studio";

export function getCsrfToken(): string {
  const el = document.querySelector('meta[name="studio-csrf"]');
  return (el?.getAttribute("content") || "").trim();
}

export function syncCsrfToken(token?: string | null): void {
  const clean = String(token || "").trim();
  if (!clean) return;
  const el = document.querySelector('meta[name="studio-csrf"]');
  if (el) el.setAttribute("content", clean);
}

async function parseResponse<T>(resp: Response): Promise<ApiResponse<T>> {
  let data: Record<string, unknown> = {};
  const text = await resp.text();
  if (text) {
    try {
      const parsed = JSON.parse(text);
      data = parsed && typeof parsed === "object" ? parsed : { ok: resp.ok };
    } catch {
      data = { ok: resp.ok, error: text.slice(0, 240) };
    }
  } else {
    data = { ok: resp.ok };
  }
  const out = data as ApiResponse<T>;
  if (out.ok === undefined) out.ok = resp.ok;
  out._httpStatus = resp.status;
  return out;
}

export async function apiGet<T = Record<string, unknown>>(
  url: string,
): Promise<ApiResponse<T>> {
  const csrf = getCsrfToken();
  const headers: Record<string, string> = { Accept: "application/json" };
  if (csrf) headers["X-Studio-CSRF"] = csrf;
  const resp = await fetch(url, {
    method: "GET",
    headers,
    credentials: "same-origin",
    cache: "no-store",
  });
  return parseResponse<T>(resp);
}

export async function apiPost<T = Record<string, unknown>>(
  url: string,
  body: Record<string, unknown> = {},
): Promise<ApiResponse<T>> {
  const csrf = getCsrfToken();
  const headers: Record<string, string> = {
    Accept: "application/json",
    "Content-Type": "application/json",
  };
  if (csrf) headers["X-Studio-CSRF"] = csrf;
  const payload = csrf && !("csrf" in body) ? { ...body, csrf } : body;
  const resp = await fetch(url, {
    method: "POST",
    headers,
    credentials: "same-origin",
    cache: "no-store",
    body: JSON.stringify(payload),
  });
  return parseResponse<T>(resp);
}

export async function apiUpload<T = Record<string, unknown>>(
  url: string,
  formData: FormData,
): Promise<ApiResponse<T>> {
  const csrf = getCsrfToken();
  const headers: Record<string, string> = { Accept: "application/json" };
  if (csrf) {
    headers["X-Studio-CSRF"] = csrf;
    if (!formData.has("csrf")) formData.append("csrf", csrf);
  }
  const resp = await fetch(url, {
    method: "POST",
    headers,
    credentials: "same-origin",
    cache: "no-store",
    body: formData,
  });
  return parseResponse<T>(resp);
}

export async function copyToClipboard(text: string): Promise<boolean> {
  if (!text) return false;
  try {
    if (navigator.clipboard && window.isSecureContext) {
      await navigator.clipboard.writeText(text);
      return true;
    }
  } catch {
    // Fallback below
  }
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.style.position = "fixed";
  ta.style.opacity = "0";
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  let ok = false;
  try {
    ok = document.execCommand("copy");
  } catch {
    ok = false;
  }
  document.body.removeChild(ta);
  return ok;
}
