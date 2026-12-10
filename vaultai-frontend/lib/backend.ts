const API_URL = process.env.NEXT_PUBLIC_API_URL;

if (!API_URL) {
  throw new Error("NEXT_PUBLIC_API_URL not set");
}

export class ApiError extends Error {
  status: number;
  detail: string;
  constructor(status: number, detail: string) {
    super(detail);
    this.name = "ApiError";
    this.status = status;
    this.detail = detail;
  }
}

export async function apiFetch(
  path: string,
  options: RequestInit = {}
) {
  const token = localStorage.getItem("token");

  const headers: HeadersInit = {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
    ...options.headers,
  };

  // Strip trailing slash to match FastAPI routes (redirect_slashes=False on backend).
  // Sending a trailing slash to HF Spaces causes a server redirect http→https
  // which browsers block during CORS preflight. No slash = no redirect.
  const [basePath, qs] = path.split('?');
  const cleanBase = basePath.length > 1 && basePath.endsWith('/')
    ? basePath.slice(0, -1)
    : basePath;
  const normPath = qs ? `${cleanBase}?${qs}` : cleanBase;

  const res = await fetch(`${API_URL}${normPath}`, {
    ...options,
    headers,
  });

  if (res.status === 401) {
    localStorage.removeItem("token");
    throw new ApiError(401, "unauthorized");
  }

  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      detail = await res.text().catch(() => res.statusText);
    }
    throw new ApiError(res.status, detail);
  }

// Handle No Content (DELETE etc.)
if (res.status === 204) {
  return null;
}

return res.json();

}

export async function getMe() {
  return apiFetch("/me");
}

export async function registerUser(data: {
  email: string;
  password: string;
}) {
  return apiFetch("/auth/register", {
    method: "POST",
    body: JSON.stringify(data),
  });
}

export async function loginUser(data: {
  email: string;
  password: string;
}) {
  return apiFetch("/auth/login", {
    method: "POST",
    body: JSON.stringify(data),
  });
}

export async function getExpenses(params?: {
  category?: string;
  sort?: string;
  order?: string;
  from_date?: string;
  to_date?: string;
}) {
  const query = new URLSearchParams();

  if (params?.category) query.append("category", params.category);
  if (params?.sort) query.append("sort", params.sort);
  if (params?.order) query.append("order", params.order);
  if (params?.from_date) query.append("from_date", params.from_date);
  if (params?.to_date) query.append("to_date", params.to_date);

  const qs = query.toString();

  return apiFetch(`/expenses${qs ? `?${qs}` : ""}`);
}


export async function createExpense(data: {
  amount: number;
  category: string;
  description?: string;
  expense_date?: string;
  extra_data?: Record<string, string>;
  predicted_category?: string;   // V8: what the form suggested; if the user changed it, the backend records the correction
}) {
  return apiFetch("/expenses", {
    method: "POST",
    body: JSON.stringify(data),
  });
}

// ─── V8 — category suggestion ────────────────────────────────────────────────

export interface CategorySuggestion {
  category: string;
  confidence: number | null;   // a local model's probability; null when the LLM or the keyword map answered
  source: "llm" | "finetuned" | "embed_lr" | "keyword";
  needs_review: boolean;       // the model is unsure: show the suggestion but ask the user to check it
}

/** Description -> suggested category. Saves nothing. Pass `signal` to cancel when the user keeps typing. */
export async function suggestCategory(text: string, signal?: AbortSignal): Promise<CategorySuggestion> {
  return apiFetch("/expenses/suggest-category", {
    method: "POST",
    body: JSON.stringify({ text }),
    signal,
  });
}

export async function getExpenseStats(
  from_date?: string,
  to_date?: string
) {
  const query = new URLSearchParams();

  if (from_date) query.append("from_date", from_date);
  if (to_date) query.append("to_date", to_date);

  const qs = query.toString();

  return apiFetch(`/expenses/stats${qs ? `?${qs}` : ""}`);
}

// UPDATE
export async function updateExpense(
  id: number,
  data: {
    amount?: number;
    category?: string;
    description?: string;
    expense_date?: string;
    extra_data?: Record<string, string>;
  }
) {
  return apiFetch(`/expenses/${id}`, {
    method: "PUT",
    body: JSON.stringify(data),
  });
}


// DELETE
export async function deleteExpense(id: number) {
  return apiFetch(`/expenses/${id}`, {
    method: "DELETE",
  });
}

// ─────────────────────────────────────────────────────────────────────────────
// V2 Extensions - Insight Intelligence Layer
// ─────────────────────────────────────────────────────────────────────────────

function getAuthHeaders(): HeadersInit {
  const token = typeof window !== "undefined" 
    ? localStorage.getItem("token") 
    : null;
  
  return {
    "Content-Type": "application/json",
    ...(token ? { Authorization: `Bearer ${token}` } : {}),
  };
}



async function handleResponse(res: Response) {
  if (res.status === 401) {
    throw new ApiError(401, "unauthorized");
  }
  if (!res.ok) {
    let detail = res.statusText;
    try {
      const body = await res.json();
      detail = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      detail = await res.text().catch(() => res.statusText);
    }
    throw new ApiError(res.status, detail);
  }
  if (res.status === 204) return null;
  return res.json();
}


// ─── Insights ────────────────────────────────────────────────────────────────

export async function getInsights() {
  const res = await fetch(`${API_URL}/insights/trends`, {
    headers: getAuthHeaders(),
  });
  
  if (!res.ok) {
    if (res.status === 401) throw new Error("unauthorized");
    throw new Error(`Failed to fetch insight: ${res.status}`);
  }
  
  return res.json();
}

export async function runInsights() {
  const res = await fetch(`${API_URL}/insights/trends`, {
    method: "POST",
    headers: getAuthHeaders(),
  });
  
  if (!res.ok) {
    if (res.status === 401) throw new Error("unauthorized");
    throw new Error(`Failed to start insight: ${res.status}`);
  }
  
  return res.json();
}

// ─── Executions ──────────────────────────────────────────────────────────────

export async function getExecution(executionId: number) {
  const res = await fetch(`${API_URL}/executions/${executionId}`, {
    headers: getAuthHeaders(),
  });
  
  if (!res.ok) {
    if (res.status === 401) throw new Error("unauthorized");
    throw new Error(`Failed to fetch execution: ${res.status}`);
  }
  
  return res.json();
}

export async function getSystemMetrics() {
  const res = await fetch(`${API_URL}/system/metrics`, {
    headers: getAuthHeaders(),
  });
  
  if (!res.ok) {
    if (res.status === 401) throw new Error("unauthorized");
    throw new Error(`Failed to fetch metrics: ${res.status}`);
  }
  
  return res.json();
}


// ─────────────────────────────────────────────────────────────────────────────
// V2 RAG Documents API
// ─────────────────────────────────────────────────────────────────────────────
export async function uploadRagDocument(file: File) {
  const formData = new FormData();
  formData.append("file", file);
  
  const token = typeof window !== "undefined" 
    ? localStorage.getItem("token") 
    : null;
  
  const res = await fetch(`${API_URL}/rag/upload`, {
    method: "POST",
    headers: {
      // Don't set Content-Type for FormData - browser sets it with boundary
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: formData,
  });
  
  return handleResponse(res);
}

export async function getRagDocuments() {
  const res = await fetch(`${API_URL}/rag/documents`, {
    method: "GET",
    headers: getAuthHeaders(),
  });
  
  const data = await handleResponse(res);
  return Array.isArray(data) ? data : [];
}

export async function deleteRagDocument(docId: number) {
  const res = await fetch(`${API_URL}/rag/documents/${docId}`, {
    method: "DELETE",
    headers: getAuthHeaders(),
  });
  
  return handleResponse(res);
}

export async function getDocumentStatus(docId: number) {
  const res = await fetch(`${API_URL}/rag/documents/${docId}/status`, {
    method: "GET",
    headers: getAuthHeaders(),
  });
  
  return handleResponse(res);
}

// ─── V3 — Plans ───────────────────────────────────────────────────────────────
// Endpoints confirmed from Swagger:
//   POST /plans/budget/   — Create Budget Plan
//   POST /plans/invest/   — Create Invest Plan
//   POST /plans/goal/     — Create Goal Plan
//   POST /plans/chat/     — Chat → returns a plan
//   GET  /plans/{id}/     — Get Plan by ID
//   GET  /plans/{id}/trace/ — Get Plan Trace

import type {
  BudgetPlan,
  InvestPlan,
  GoalPlan,
  Plan,
  ChatResponse,
} from "./types/plans";

export async function createBudgetPlan(payload: Record<string, unknown>): Promise<BudgetPlan> {
  const res = await fetch(`${API_URL}/plans/budget`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  return handleResponse(res);
}

export async function createInvestPlan(payload: Record<string, unknown>): Promise<InvestPlan> {
  const res = await fetch(`${API_URL}/plans/invest`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  return handleResponse(res);
}

export async function createGoalPlan(payload: Record<string, unknown>): Promise<GoalPlan> {
  const res = await fetch(`${API_URL}/plans/goal`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  return handleResponse(res);
}

export async function sendChatMessage(payload: {
  message: string;
  income_monthly?:     number;
  savings_target_pct?: number;
  fixed_categories?:   string[];
  investment_amount?:  number;
  risk_profile?:       string;
  horizon_months?:     number;
  goal_type?:          string;
  target_amount?:      number;
  current_savings?:    number;
  monthly_savings?:    number;
  annual_rate?:        number;
}): Promise<Record<string, unknown>> {
  // Use apiFetch so token handling, URL normalisation, and error throwing
  // are all handled consistently. 422 detail bubbles up as ApiError.
  return apiFetch("/plans/chat", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}


export async function getPlan(planId: string): Promise<Plan> {
  const res = await fetch(`${API_URL}/plans/${planId}`, { headers: getAuthHeaders() });
  return handleResponse(res);
}

export async function getPlanTrace(planId: string) {
  const res = await fetch(`${API_URL}/plans/${planId}/trace`, { headers: getAuthHeaders() });
  return handleResponse(res);
}

// ─── TypeScript Types ─────────────────────────────────────────────────────────

export interface InsightResponse {
  status: "ready" | "stale" | "unavailable" | "error";
  degraded?: boolean;
  confidence?: number;
  data?: {
    summary: string;
    explanation: string | null;
    metrics: {
      rolling: {
        "30_day_avg": number;
        "60_day_avg": number;
        "90_day_avg": number;
      };
      monthly: {
        current_month: number;
        previous_month: number;
        percent_change: number;
      };
      trend_type: string;
      categories: { category: string; total: number }[];
    };
  };
  artifact_id?: number;
  created_at?: string;
  generated_from_execution?: number;
  stable?: boolean;
  pipeline_version?: string;
  execution_required?: boolean;
  message?: string;
}

export interface ExecutionResponse {
  execution_id: number;
  status: string;
  is_terminal: boolean;
  result?: unknown;
  error?: string;
  error_code?: string;
}

export interface RagDocument {
  id: number;
  filename: string;
  trust_level: number;
  active: boolean;
  uploaded_at: string;
  version: number;
  status?: string;
}

export interface SystemMetrics {
  executions: {
    total: number;
    success: number;
    fallback: number;
    failed: number;
  };
  rates: {
    success_rate: number;
    fallback_rate: number;
    cache_hit_rate: number;
  };
  performance: {
    avg_execution_time_seconds: number;
  };
  artifacts: {
    total: number;
  };
}

// ─────────────────────────────────────────────────────────────────────────────
// V5 — Bill scanner
//   POST   /bills/upload        upload a PDF/JPG/PNG/WEBP (202 new, 200 duplicate)
//   GET    /bills               my bills, newest first
//   GET    /bills/{id}          one bill: poll until status is "ready" or "failed"
//   POST   /bills/{id}/confirm  turn the reviewed draft into real expenses
//   DELETE /bills/{id}          remove a bill record (saved expenses are kept)
// ─────────────────────────────────────────────────────────────────────────────

export type BillStatus = "processing" | "ready" | "confirmed" | "failed";

export interface BillItem {
  description: string;
  amount: number;
  quantity: number | null;
  category: string;
  // V8: "extractor" (the bill model), "derived" (the taxes line) or the category model that filled it in.
  category_source?: string;
  needs_review?: boolean;            // no confident category: ask the user to check it
}

export interface BillDraft {
  merchant: string | null;
  bill_date: string | null;          // "YYYY-MM-DD"
  currency: string;
  total: number | null;
  items: BillItem[];
  warnings: string[];
  source: string | null;             // "pdf_text" (the PDF's own text) | "vision" (an AI read the pictures)
}

export interface Bill {
  id: number;
  status: BillStatus;
  original_filename: string;
  content_type: string;
  page_count: number | null;
  source: string | null;
  draft: BillDraft | null;
  error: string | null;
  created_at: string | null;
  duplicate: boolean;
}

export interface BillConfirmExpense {
  amount: number;
  category: string;
  description?: string;
  expense_date?: string;
  predicted_category?: string;       // what the model suggested; lets the backend record corrections
}

export interface BillConfirmPayload {
  expenses: BillConfirmExpense[];
  merchant?: string;
}

export async function uploadBill(file: File): Promise<Bill> {
  const formData = new FormData();
  formData.append("file", file);

  const token = typeof window !== "undefined" ? localStorage.getItem("token") : null;

  const res = await fetch(`${API_URL}/bills/upload`, {
    method: "POST",
    headers: {
      // No Content-Type here: the browser adds it, with the multipart boundary.
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: formData,
  });

  return handleResponse(res);
}

// ─── Voice and expense parsing (V6) ──────────────────────────────────────────

/** One expense the AI found in a sentence. Nothing is saved until the user confirms it. */
export interface ExpenseDraft {
  amount: number;
  category: string;
  description: string | null;
  expense_date: string;        // YYYY-MM-DD
  // V8: "parser" when the parse model chose the category, else the category model that filled it in
  // (llm | finetuned | embed_lr | keyword). Absent on drafts from the offline fallback parser.
  category_source?: string;
  needs_review?: boolean;      // unsure: ask the user to check the category
}

export interface Transcript {
  text: string;
  language: string | null;
  duration: number | null;
}

/** Recording -> text. `language` is a hint ("en" or "hi"); leave it out to auto-detect. */
export async function transcribeAudio(recording: Blob, filename: string, language?: "en" | "hi"): Promise<Transcript> {
  const formData = new FormData();
  formData.append("file", recording, filename);
  if (language) formData.append("language", language);

  const token = typeof window !== "undefined" ? localStorage.getItem("token") : null;

  const res = await fetch(`${API_URL}/voice/transcribe`, {
    method: "POST",
    headers: {
      // No Content-Type here: the browser adds it, with the multipart boundary.
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
    },
    body: formData,
  });

  return handleResponse(res);
}

/** A typed or spoken sentence -> expense drafts (possibly none). Saves nothing. */
export async function parseExpenseText(text: string): Promise<{ drafts: ExpenseDraft[] }> {
  return apiFetch("/expenses/parse", {
    method: "POST",
    body: JSON.stringify({ text }),
  });
}

export async function getBills(): Promise<Bill[]> {
  const res = await fetch(`${API_URL}/bills`, { headers: getAuthHeaders() });
  const data = await handleResponse(res);
  return Array.isArray(data) ? data : [];
}

export async function getBill(id: number): Promise<Bill> {
  const res = await fetch(`${API_URL}/bills/${id}`, { headers: getAuthHeaders() });
  return handleResponse(res);
}

export async function confirmBill(
  id: number,
  payload: BillConfirmPayload
): Promise<{ created: number; expense_ids: number[] }> {
  const res = await fetch(`${API_URL}/bills/${id}/confirm`, {
    method: "POST",
    headers: getAuthHeaders(),
    body: JSON.stringify(payload),
  });
  return handleResponse(res);
}

export async function deleteBill(id: number) {
  const res = await fetch(`${API_URL}/bills/${id}`, {
    method: "DELETE",
    headers: getAuthHeaders(),
  });
  return handleResponse(res);
}