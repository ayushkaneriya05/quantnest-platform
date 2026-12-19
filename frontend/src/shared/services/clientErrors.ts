import api from "./api";

export type ClientErrorCategory = "render_failure" | "app_failure" | "load_failure";

export interface ClientErrorContext {
  route?: string;
  message?: string;
  stack?: string;
  component?: string;
}

const REPORT_WINDOW_MS = 30_000;
const MAX_REPORTS_PER_WINDOW = 5;
const ALLOWED_CATEGORIES = new Set<ClientErrorCategory>([
  "render_failure",
  "app_failure",
  "load_failure",
]);
const recentTimestamps: number[] = [];

function normalizeCategory(raw: string): ClientErrorCategory {
  if (raw === "panel_render_failure" || raw === "render_failure") {
    return "render_failure";
  }
  if (ALLOWED_CATEGORIES.has(raw as ClientErrorCategory)) {
    return raw as ClientErrorCategory;
  }
  return "app_failure";
}

export function reportClientError(category: string, context?: ClientErrorContext): void {
  const now = Date.now();
  while (recentTimestamps.length && now - recentTimestamps[0] > REPORT_WINDOW_MS) {
    recentTimestamps.shift();
  }
  if (recentTimestamps.length >= MAX_REPORTS_PER_WINDOW) return;
  recentTimestamps.push(now);

  const normalized = normalizeCategory(category);
  if ((import.meta.env as Record<string, unknown>)?.DEV && context) {
    console.debug("[ClientErrorTelemetry]", normalized, context);
  }
  // Backend ClientErrorView enforces strict privacy-safe { category } schema only.
  api.post("/support/client-errors/", { category: normalized }).catch(() => {});
}
