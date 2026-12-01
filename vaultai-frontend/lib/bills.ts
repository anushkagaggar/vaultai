// Pure helpers for the bill scanner (no React, no network), so the rules are easy to read and test.

import type { BillConfirmPayload, BillDraft } from "./backend";
import { DEFAULT_CATEGORY } from "./categories";

// ── Upload rules (mirror backend/app/routes/bills.py and services/ocr.py) ──────

export const MAX_BILL_BYTES = 8 * 1024 * 1024;
export const ACCEPT_ATTR = ".pdf,.jpg,.jpeg,.png,.webp,application/pdf,image/jpeg,image/png,image/webp";
const ACCEPTED_TYPES = ["application/pdf", "image/jpeg", "image/png", "image/webp"];

/** A message for the user if the file cannot be uploaded, otherwise null. The server checks again. */
export function validateBillFile(file: File): string | null {
  if (file.size === 0) return "That file is empty.";
  if (file.size > MAX_BILL_BYTES) return "That file is too large (the limit is 8 MB).";
  const name = file.name.toLowerCase();
  const supported = ACCEPTED_TYPES.includes(file.type) || /\.(pdf|jpe?g|png|webp)$/.test(name);
  if (!supported) {
    return "Upload a PDF, JPG, PNG or WEBP file. For iPhone HEIC photos, switch the camera format to 'Most Compatible' or share the photo as a JPG.";
  }
  return null;
}

// ── Numbers, dates, money ──────────────────────────────────────────────────────

/** "₹1,200.50" -> 1200.5. Anything unreadable becomes 0 (and is then flagged as invalid). */
export function parseAmount(text: string): number {
  const value = parseFloat(text.replace(/[^\d.]/g, ""));
  return Number.isFinite(value) ? value : 0;
}

export function round2(value: number): number {
  return Math.round(value * 100) / 100;
}

/** Exact rupees with paise ("₹1,234.50"). formatIndianCurrency in planUtils rounds to K/L/Cr, which is wrong for a bill. */
export function formatRupees(value: number): string {
  return "₹" + value.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

/** Today as YYYY-MM-DD in the user's own timezone (toISOString would use UTC and can be a day off in India). */
export function todayLocal(): string {
  return new Date().toLocaleDateString("en-CA");
}

/** The backend sends naive UTC timestamps ("2026-12-01T10:00:00"). Without a "Z" the browser would read them as local time. */
export function parseServerDate(value: string): Date {
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(value) ? value : value + "Z");
}

// ── The review table ───────────────────────────────────────────────────────────

export interface ReviewRow {
  key: string;
  include: boolean;
  description: string;
  amount: string;               // kept as text while the user types
  category: string;
  predicted: string | null;     // the category suggested by the model (null for lines the user added)
}

let sequence = 0;
export function nextRowKey(): string {
  sequence += 1;
  return `row-${sequence}`;
}

export function rowsFromDraft(draft: BillDraft): ReviewRow[] {
  return draft.items.map((item) => ({
    key: nextRowKey(),
    include: true,
    description: item.description,
    amount: String(item.amount),
    category: item.category,
    predicted: item.category,
  }));
}

export function blankRow(): ReviewRow {
  return { key: nextRowKey(), include: true, description: "", amount: "", category: DEFAULT_CATEGORY, predicted: null };
}

/** The category holding the most money. Used as the default for a merged expense. */
export function dominantCategory(rows: { amount: number; category: string }[]): string {
  const totals = new Map<string, number>();
  for (const row of rows) totals.set(row.category, (totals.get(row.category) ?? 0) + row.amount);
  let best: string = DEFAULT_CATEGORY;
  let bestAmount = -1;
  for (const [category, amount] of totals) {
    if (amount > bestAmount) {
      best = category;
      bestAmount = amount;
    }
  }
  return best;
}

export function includedRows(rows: ReviewRow[]): ReviewRow[] {
  return rows.filter((row) => row.include);
}

export function includedTotal(rows: ReviewRow[]): number {
  return round2(includedRows(rows).reduce((sum, row) => sum + parseAmount(row.amount), 0));
}

/** Why the draft cannot be saved yet, or null if it can. */
export function savingProblem(rows: ReviewRow[], merge: boolean, mergeCategory: string): string | null {
  const chosen = includedRows(rows);
  if (chosen.length === 0) return "Select at least one line to save.";
  if (chosen.some((row) => parseAmount(row.amount) <= 0)) return "Every selected line needs an amount above 0.";
  if (merge ? !mergeCategory.trim() : chosen.some((row) => !row.category.trim())) return "Choose a category for each line.";
  return null;
}

export function buildPayload(args: {
  rows: ReviewRow[];
  merchant: string;
  billDate: string;
  merge: boolean;
  mergeCategory: string;
}): BillConfirmPayload {
  const { rows, merchant, billDate, merge, mergeCategory } = args;
  const chosen = includedRows(rows);
  const merchantName = merchant.trim();

  if (merge) {
    const predicted = dominantCategory(
      chosen.map((row) => ({ amount: parseAmount(row.amount), category: row.predicted ?? row.category }))
    );
    return {
      merchant: merchantName || undefined,
      expenses: [
        {
          amount: includedTotal(rows),
          category: mergeCategory.trim(),
          description: (merchantName || "Bill").slice(0, 255),
          expense_date: billDate,
          predicted_category: predicted,
        },
      ],
    };
  }

  return {
    merchant: merchantName || undefined,
    expenses: chosen.map((row) => ({
      amount: round2(parseAmount(row.amount)),
      category: row.category.trim(),
      description: row.description.trim().slice(0, 255) || undefined,
      expense_date: billDate,
      predicted_category: row.predicted ?? undefined,
    })),
  };
}

// ── Short labels ───────────────────────────────────────────────────────────────

export function confidenceTone(confidence: number): { color: string; bg: string; label: string } {
  if (confidence >= 80) return { color: "#22C55E", bg: "rgba(34,197,94,0.12)", label: "Good" };
  if (confidence >= 60) return { color: "#F59E0B", bg: "rgba(245,158,11,0.12)", label: "Fair" };
  return { color: "#EF4444", bg: "rgba(239,68,68,0.12)", label: "Low" };
}
