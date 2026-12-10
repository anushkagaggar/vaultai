"use client";

import { useMemo, useState } from "react";
import type { BillConfirmPayload, BillDraft } from "../../lib/backend";
import { CATEGORIES } from "../../lib/categories";
import {
  blankRow,
  buildPayload,
  dominantCategory,
  formatRupees,
  includedRows,
  includedTotal,
  parseAmount,
  rowsFromDraft,
  savingProblem,
  todayLocal,
} from "../../lib/bills";
import type { ReviewRow } from "../../lib/bills";

const input: React.CSSProperties = {
  padding: "8px 10px",
  borderRadius: 8,
  border: "1px solid #2E3248",
  background: "#22263A",
  color: "#F1F5F9",
  fontSize: 14,
  outline: "none",
  boxSizing: "border-box",
  width: "100%",
};

const GRID = "28px minmax(140px, 1fr) 120px 150px 32px";

function categoryOptions(current: string): string[] {
  // A category the model invented (or a user typed earlier) must stay selectable.
  return (CATEGORIES as readonly string[]).includes(current) || !current ? [...CATEGORIES] : [...CATEGORIES, current];
}

export function BillReviewTable({
  draft,
  filename,
  saving,
  error,
  onConfirm,
  onDiscard,
}: {
  draft: BillDraft;
  filename: string;
  saving: boolean;
  error: string | null;
  onConfirm: (payload: BillConfirmPayload) => void;
  onDiscard: () => void;
}) {
  const [rows, setRows] = useState<ReviewRow[]>(() => rowsFromDraft(draft));
  const [merchant, setMerchant] = useState(draft.merchant ?? "");
  const [billDate, setBillDate] = useState(draft.bill_date ?? todayLocal());
  const [merge, setMerge] = useState(false);
  const [mergeCategory, setMergeCategory] = useState(() =>
    dominantCategory(draft.items.map((item) => ({ amount: item.amount, category: item.category })))
  );

  const chosen = includedRows(rows);
  const selectedTotal = includedTotal(rows);
  const problem = savingProblem(rows, merge, mergeCategory);
  const outputCount = merge ? 1 : chosen.length;

  const gap = useMemo(
    () => (draft.total != null ? Math.round((selectedTotal - draft.total) * 100) / 100 : null),
    [draft.total, selectedTotal]
  );

  const update = (key: string, patch: Partial<ReviewRow>) =>
    setRows((current) => current.map((row) => (row.key === key ? { ...row, ...patch } : row)));

  const remove = (key: string) => setRows((current) => current.filter((row) => row.key !== key));

  const save = () => {
    if (problem || saving) return;
    onConfirm(buildPayload({ rows, merchant, billDate, merge, mergeCategory }));
  };

  return (
    <div style={{ background: "#1A1D27", border: "1px solid #2E3248", borderRadius: 12, padding: 20 }}>
      {/* Header: what was read */}
      <div style={{ display: "flex", justifyContent: "space-between", alignItems: "flex-start", gap: 12, flexWrap: "wrap", marginBottom: 16 }}>
        <div>
          <p style={{ margin: 0, fontSize: 15, fontWeight: 600, color: "#F1F5F9" }}>Check what was read</p>
          <p style={{ margin: "4px 0 0", fontSize: 12, color: "#475569", wordBreak: "break-all" }}>{filename}</p>
        </div>
        <div style={{ display: "flex", gap: 8, flexWrap: "wrap" }}>
          {draft.source === "pdf_text" && <Pill color="#22C55E" bg="rgba(34,197,94,0.12)">Read from the PDF&apos;s own text</Pill>}
          {draft.source === "vision" && <Pill color="#F59E0B" bg="rgba(245,158,11,0.12)">Read from the picture by AI: check each line</Pill>}
        </div>
      </div>

      {/* Warnings from the checks on the server */}
      {draft.warnings.length > 0 && (
        <div
          role="alert"
          style={{
            marginBottom: 16,
            padding: "10px 14px",
            background: "rgba(245,158,11,0.08)",
            border: "1px solid rgba(245,158,11,0.25)",
            borderRadius: 8,
            fontSize: 13,
            color: "#F59E0B",
            lineHeight: 1.5,
          }}
        >
          {draft.warnings.map((warning, index) => (
            <div key={index}>⚠ {warning}</div>
          ))}
        </div>
      )}

      {rows.some((row) => row.unsure) && !merge && (
        <div style={{ marginBottom: 12, fontSize: 12, color: "#F59E0B" }}>
          Categories outlined in amber are a guess. Please check them.
        </div>
      )}

      {/* Merchant and date apply to every line */}
      <div style={{ display: "flex", gap: 12, flexWrap: "wrap", marginBottom: 16 }}>
        <label style={{ flex: 1, minWidth: 200 }}>
          <span style={labelStyle}>Merchant</span>
          <input style={input} value={merchant} onChange={(e) => setMerchant(e.target.value)} placeholder="Where was this?" maxLength={255} />
        </label>
        <label style={{ width: 170 }}>
          <span style={labelStyle}>Bill date</span>
          <input style={input} type="date" value={billDate} onChange={(e) => setBillDate(e.target.value)} />
        </label>
      </div>

      {/* Lines */}
      <div style={{ display: "grid", gridTemplateColumns: GRID, gap: 8, alignItems: "center", padding: "0 0 6px", fontSize: 11, color: "#475569", textTransform: "uppercase", letterSpacing: "0.04em" }}>
        <span />
        <span>Description</span>
        <span>Amount (₹)</span>
        <span>Category</span>
        <span />
      </div>

      <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
        {rows.map((row) => {
          const invalid = row.include && parseAmount(row.amount) <= 0;
          return (
            <div key={row.key} style={{ display: "grid", gridTemplateColumns: GRID, gap: 8, alignItems: "center", opacity: row.include ? 1 : 0.45 }}>
              <input
                type="checkbox"
                checked={row.include}
                onChange={(e) => update(row.key, { include: e.target.checked })}
                aria-label="Include this line"
                style={{ width: 18, height: 18, accentColor: "#6366F1" }}
              />
              <input
                style={input}
                value={row.description}
                onChange={(e) => update(row.key, { description: e.target.value })}
                placeholder="Description"
                maxLength={255}
              />
              {/* text + decimal keypad, not type="number": people type "₹450" and number inputs then give "" */}
              <input
                style={{ ...input, borderColor: invalid ? "#EF4444" : "#2E3248" }}
                type="text"
                inputMode="decimal"
                value={row.amount}
                onChange={(e) => update(row.key, { amount: e.target.value })}
                placeholder="0.00"
                aria-invalid={invalid}
              />
              <select
                style={{ ...input, opacity: merge ? 0.5 : 1, border: row.unsure && !merge ? "1px solid #F59E0B" : input.border }}
                value={row.category}
                disabled={merge}
                onChange={(e) => update(row.key, { category: e.target.value, unsure: false })}
                title={row.unsure ? "Not sure about this category, please check it" : undefined}
              >
                {categoryOptions(row.category).map((category) => (
                  <option key={category} value={category}>{category}</option>
                ))}
              </select>
              <button
                type="button"
                onClick={() => remove(row.key)}
                aria-label="Remove this line"
                title="Remove this line"
                style={{ background: "transparent", border: "none", color: "#475569", cursor: "pointer", fontSize: 18 }}
              >
                ×
              </button>
            </div>
          );
        })}
      </div>

      <button
        type="button"
        onClick={() => setRows((current) => [...current, blankRow()])}
        style={{ marginTop: 12, padding: "7px 14px", borderRadius: 8, fontSize: 13, color: "#94A3B8", background: "transparent", border: "1px dashed #2E3248", cursor: "pointer" }}
      >
        + Add a line
      </button>

      {/* Merge */}
      <label style={{ display: "flex", alignItems: "center", gap: 10, marginTop: 20, fontSize: 14, color: "#94A3B8", cursor: "pointer" }}>
        <input type="checkbox" checked={merge} onChange={(e) => setMerge(e.target.checked)} style={{ width: 18, height: 18, accentColor: "#6366F1" }} />
        Save as one expense instead of {chosen.length === 1 ? "a single line" : `${chosen.length} lines`}
      </label>

      {merge && (
        <div style={{ marginTop: 10, padding: "12px 14px", background: "#22263A", border: "1px solid #2E3248", borderRadius: 8, display: "flex", gap: 12, alignItems: "center", flexWrap: "wrap" }}>
          <span style={{ fontSize: 13, color: "#94A3B8", flex: 1, minWidth: 180 }}>
            One expense of <strong style={{ color: "#F1F5F9" }}>{formatRupees(selectedTotal)}</strong> described as &ldquo;{merchant.trim() || "Bill"}&rdquo;
          </span>
          <select style={{ ...input, width: 160 }} value={mergeCategory} onChange={(e) => setMergeCategory(e.target.value)}>
            {categoryOptions(mergeCategory).map((category) => (
              <option key={category} value={category}>{category}</option>
            ))}
          </select>
        </div>
      )}

      {/* Totals */}
      <div style={{ marginTop: 20, paddingTop: 14, borderTop: "1px solid #2E3248", display: "flex", justifyContent: "space-between", flexWrap: "wrap", gap: 8, fontSize: 14 }}>
        <span style={{ color: "#94A3B8" }}>
          Selected: <strong style={{ color: "#F1F5F9" }}>{formatRupees(selectedTotal)}</strong>{" "}
          <span style={{ color: "#475569" }}>({chosen.length} of {rows.length} lines)</span>
        </span>
        {draft.total != null && (
          <span style={{ color: gap !== null && Math.abs(gap) > 1 ? "#F59E0B" : "#475569" }}>
            Bill total: {formatRupees(draft.total)}
            {gap !== null && Math.abs(gap) > 1 && ` (${gap > 0 ? "+" : "−"}${formatRupees(Math.abs(gap))} vs selected)`}
          </span>
        )}
      </div>

      {error && (
        <div role="alert" style={{ marginTop: 14, padding: "10px 14px", background: "rgba(239,68,68,0.08)", border: "1px solid rgba(239,68,68,0.2)", borderRadius: 8, fontSize: 13, color: "#EF4444" }}>
          ⚠ {error}
        </div>
      )}

      {/* Actions */}
      <div style={{ marginTop: 16, display: "flex", gap: 10, alignItems: "center", flexWrap: "wrap" }}>
        <button
          type="button"
          onClick={save}
          disabled={Boolean(problem) || saving}
          style={{
            padding: "10px 22px",
            borderRadius: 8,
            fontSize: 14,
            fontWeight: 600,
            color: "white",
            background: "#6366F1",
            border: "none",
            cursor: problem || saving ? "not-allowed" : "pointer",
            opacity: problem || saving ? 0.5 : 1,
          }}
        >
          {saving ? "Saving..." : `Save ${outputCount} expense${outputCount === 1 ? "" : "s"}`}
        </button>
        <button
          type="button"
          onClick={onDiscard}
          disabled={saving}
          style={{ padding: "10px 18px", borderRadius: 8, fontSize: 14, color: "#EF4444", background: "transparent", border: "1px solid rgba(239,68,68,0.3)", cursor: saving ? "not-allowed" : "pointer" }}
        >
          Discard
        </button>
        {problem && <span style={{ fontSize: 13, color: "#F59E0B" }}>{problem}</span>}
      </div>
    </div>
  );
}

const labelStyle: React.CSSProperties = { display: "block", fontSize: 11, color: "#475569", marginBottom: 4, textTransform: "uppercase", letterSpacing: "0.04em" };

function Pill({ children, color, bg }: { children: React.ReactNode; color: string; bg: string }) {
  return (
    <span style={{ fontSize: 11, padding: "3px 10px", borderRadius: 99, fontWeight: 600, color, background: bg, whiteSpace: "nowrap" }}>
      {children}
    </span>
  );
}
