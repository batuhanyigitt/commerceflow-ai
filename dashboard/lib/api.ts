import "server-only";
import { connection } from "next/server";

export type ReviewStatus = "pending" | "approved" | "rejected";

export type ReviewSummary = {
  review_id: number;
  order_id: number;
  status: ReviewStatus;
  ai_status: string;
  created_at: string | null;
  decided_at: string | null;
};

export type ReviewPage = {
  items: ReviewSummary[];
  next_after_id: number | null;
};

export async function apiRequest(path: string, init?: RequestInit): Promise<Response> {
  const key = process.env.DASHBOARD_API_KEY;
  if (!key) throw new Error("Dashboard API is not configured");

  const base = process.env.API_BASE_URL ?? "http://127.0.0.1:8000";
  const headers = new Headers(init?.headers);
  headers.set("Authorization", `Bearer ${key}`);
  return fetch(new URL(path, base), {
    ...init,
    headers,
    cache: "no-store",
    redirect: "error",
    signal: AbortSignal.timeout(5000),
  });
}

export async function apiGet<T>(path: string): Promise<T> {
  // Panel data is per request. Without this, a page that reads no request data (no searchParams) is rendered
  // once at build time, when the API and its key are not there, and that empty result would be served forever.
  await connection();
  const response = await apiRequest(path);
  if (!response.ok) throw new Error(`Dashboard API returned ${response.status}`);
  return (await response.json()) as T;
}
