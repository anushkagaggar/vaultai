"use client";
import { useState } from "react";
import { createExpense, type ApiError, type ExpenseDraft } from "../../lib/backend";
import { nextRowKey, parseAmount, todayLocal } from "../../lib/bills";
import { CATEGORIES, DEFAULT_CATEGORY } from "../../lib/categories";

interface Row {
  key: string;
  amount: string;
  category: string;
  description: string;
  date: string;
  predicted: string | null;   // the category the AI suggested; if the user changes it, the backend records the correction
  unsure: boolean;            // the AI was not sure of the category
}

const input: React.CSSProperties = {
  width: "100%",
  boxSizing: "border-box",
  background: "#12141C",
  border: "1px solid #2E3248",
  borderRadius: 8,
  padding: "7px 9px",
  color: "#F1F5F9",
  fontSize: 13,
  outline: "none",
  fontFamily: "inherit",
  colorScheme: "dark",
};

function toRow(draft: ExpenseDraft): Row {
  const known = CATEGORIES.find((category) => category.toLowerCase() === draft.category.toLowerCase());
  return {
    key: nextRowKey(),
    amount: String(draft.amount),
    category: known ?? DEFAULT_CATEGORY,
    description: draft.description ?? "",
    date: draft.expense_date || todayLocal(),
    // Only the server's drafts count as a prediction; the offline fallback parser's keyword guess does not.
    predicted: draft.category_source ? known ?? null : null,
    unsure: Boolean(draft.needs_review),
  };
}

function problemWith(row: Row): string | null {
  if (parseAmount(row.amount) <= 0) return "Enter an amount above 0.";
  if (!row.date) return "Pick a date.";
  if (row.description.length > 255) return "The description is too long.";
  return null;
}

/**
 * "Is this right?" card for expenses read from a typed or spoken sentence. Everything is editable.
 * Nothing is saved until the user presses Save. Each expense is a separate request, so if one fails the
 * ones already saved are marked done and only the rest stay on the card.
 */
export function ExpenseConfirmCard({
  drafts,
  onDone,
  onCancel,
  onUnauthorized,
}: {
  drafts: ExpenseDraft[];
  onDone: (summary: string) => void;
  onCancel: () => void;
  onUnauthorized: () => void;
}) {
  const [rows, setRows] = useState<Row[]>(() => drafts.map(toRow));
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [savedLines, setSavedLines] = useState<string[]>([]);

  const update = (key: string, patch: Partial<Row>) =>
    setRows((current) => current.map((row) => (row.key === key ? { ...row, ...patch } : row)));
  const remove = (key: string) => setRows((current) => current.filter((row) => row.key !== key));

  const problems = rows.map(problemWith);
  const firstProblem = problems.find((problem) => problem !== null) ?? null;

  const save = async () => {
    if (saving || rows.length === 0 || firstProblem) return;
    setSaving(true);
    setError(null);

    const lines = [...savedLines];
    let remaining = rows;
    for (const row of rows) {
      const amount = Math.round(parseAmount(row.amount) * 100) / 100;
      try {
        await createExpense({
          amount,
          category: row.category,
          description: row.description.trim() || undefined,
          expense_date: row.date,
          predicted_category: row.predicted ?? undefined,
        });
      } catch (err) {
        const e = err as ApiError;
        if (e.status === 401) {
          onUnauthorized();
          return;
        }
        setRows(remaining);
        setSavedLines(lines);
        setError(
          (lines.length > 0 ? `Saved ${lines.length}, but "${row.description || row.category}" failed: ` : "Could not save: ") +
            (e.detail || "please try again.")
        );
        setSaving(false);
        return;
      }
      lines.push(`₹${amount} under **${row.category}**${row.description.trim() ? ` — "${row.description.trim()}"` : ""} on ${row.date}`);
      remaining = remaining.filter((r) => r.key !== row.key);
    }

    onDone(lines.length === 1 ? `Saved: ${lines[0]}.` : `Saved ${lines.length} expenses:\n${lines.map((line) => `• ${line}`).join("\n")}`);
  };

  return (
    <div
      style={{ marginTop: 8, width: "100%", minWidth: 280, padding: 14, background: "#1A1D27", border: "1px solid #2E3248", borderRadius: 12, display: "flex", flexDirection: "column", gap: 10 }}
    >
      {savedLines.length > 0 && (
        <div style={{ fontSize: 12, color: "#10B981" }}>Already saved: {savedLines.length}</div>
      )}

      {rows.map((row, index) => (
        <div key={row.key} style={{ display: "grid", gridTemplateColumns: "minmax(80px,0.8fr) minmax(110px,1fr) minmax(120px,1.6fr) minmax(130px,1fr) auto", gap: 8, alignItems: "center" }}>
          <input
            style={{ ...input, borderColor: problems[index] ? "#EF4444" : "#2E3248" }}
            value={row.amount}
            onChange={(e) => update(row.key, { amount: e.target.value })}
            inputMode="decimal"
            aria-label="Amount in rupees"
            placeholder="₹ amount"
          />
          <select
            style={{ ...input, borderColor: row.unsure ? "#F59E0B" : "#2E3248" }}
            value={row.category}
            onChange={(e) => update(row.key, { category: e.target.value, unsure: false })}
            aria-label="Category"
            title={row.unsure ? "Not sure about this category, please check it" : undefined}
          >
            {CATEGORIES.map((category) => (
              <option key={category} value={category}>{category}</option>
            ))}
          </select>
          <input
            style={input}
            value={row.description}
            onChange={(e) => update(row.key, { description: e.target.value })}
            maxLength={255}
            aria-label="Description"
            placeholder="What was it?"
          />
          <input style={input} type="date" value={row.date} max={todayLocal()} onChange={(e) => update(row.key, { date: e.target.value })} aria-label="Date" />
          {rows.length > 1 ? (
            <button
              type="button"
              onClick={() => remove(row.key)}
              aria-label="Remove this expense"
              title="Remove"
              style={{ background: "none", border: "none", color: "#64748B", cursor: "pointer", fontSize: 18, lineHeight: 1 }}
            >
              ×
            </button>
          ) : (
            <span />
          )}
        </div>
      ))}

      {rows.some((row) => row.unsure) && (
        <div style={{ fontSize: 12, color: "#F59E0B" }}>Categories outlined in amber are a guess. Please check them.</div>
      )}

      {(error || firstProblem) && (
        <div style={{ fontSize: 12, color: error ? "#EF4444" : "#F59E0B" }}>{error ?? firstProblem}</div>
      )}

      <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
        <button
          type="button"
          onClick={save}
          disabled={saving || rows.length === 0 || firstProblem !== null}
          style={{
            padding: "8px 16px",
            borderRadius: 8,
            border: "none",
            background: saving || firstProblem ? "#22263A" : "#6366F1",
            color: saving || firstProblem ? "#64748B" : "white",
            fontSize: 13,
            fontWeight: 600,
            cursor: saving || firstProblem ? "not-allowed" : "pointer",
          }}
        >
          {saving ? "Saving…" : `Save ${rows.length} expense${rows.length === 1 ? "" : "s"}`}
        </button>
        <button
          type="button"
          onClick={onCancel}
          disabled={saving}
          style={{ padding: "8px 14px", borderRadius: 8, border: "1px solid #2E3248", background: "transparent", color: "#94A3B8", fontSize: 13, cursor: saving ? "not-allowed" : "pointer" }}
        >
          Cancel
        </button>
        <span style={{ fontSize: 11, color: "#475569" }}>Nothing is saved until you press Save.</span>
      </div>
    </div>
  );
}
