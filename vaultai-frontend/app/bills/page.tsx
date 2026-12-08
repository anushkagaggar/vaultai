"use client";

import Link from "next/link";
import { useCallback, useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import { ApiError, confirmBill, deleteBill, getBill, getBills, uploadBill } from "../../lib/backend";
import type { Bill, BillConfirmPayload } from "../../lib/backend";
import { ACCEPT_ATTR, formatRupees, parseServerDate, validateBillFile } from "../../lib/bills";
import AuthenticatedLayout from "../components/Authenticatedlayout";
import { BillReviewTable } from "../components/BillReviewTable";
import { EmptyState } from "../components/EmptyState";
import { UploadDropzone } from "../components/UploadDropzone";

const POLL_EVERY_MS = 2500;
const GIVE_UP_AFTER_MS = 150_000;   // the server marks a bill failed after 120 s

const STATUS_STYLE: Record<Bill["status"], { label: string; color: string; bg: string }> = {
  processing: { label: "Reading…",  color: "#6366F1", bg: "rgba(99,102,241,0.12)" },
  ready:      { label: "Ready to review", color: "#F59E0B", bg: "rgba(245,158,11,0.12)" },
  confirmed:  { label: "Saved",     color: "#22C55E", bg: "rgba(34,197,94,0.12)" },
  failed:     { label: "Failed",    color: "#EF4444", bg: "rgba(239,68,68,0.12)" },
};

function messageOf(error: unknown, fallback: string): string {
  if (error instanceof ApiError) return error.detail || fallback;
  if (error instanceof Error) return error.message || fallback;
  return fallback;
}

export default function BillsPage() {
  const router = useRouter();

  const [bills, setBills] = useState<Bill[]>([]);
  const [loading, setLoading] = useState(true);
  const [active, setActive] = useState<Bill | null>(null);     // the bill being read or reviewed
  const [uploading, setUploading] = useState(false);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);
  const [saved, setSaved] = useState<number | null>(null);      // how many expenses the last confirm created

  // One place decides what to do with a failed call: a lost login goes to /auth, anything else is shown.
  const fail = useCallback(
    (e: unknown, fallback: string, show: (message: string) => void) => {
      const message = messageOf(e, fallback);
      if (message === "unauthorized") router.push("/auth");
      else show(message);
    },
    [router]
  );

  const refreshList = useCallback(async () => {
    try {
      setBills(await getBills());
    } catch (e) {
      fail(e, "Could not load your bills.", setError);
    } finally {
      setLoading(false);
    }
  }, [fail]);

  useEffect(() => {
    refreshList();
  }, [refreshList]);

  // While a bill is being read, ask the server every few seconds. Stops on its own and on leaving the page.
  const activeId = active?.id;
  const activeStatus = active?.status;
  useEffect(() => {
    if (activeId === undefined || activeStatus !== "processing") return;

    let cancelled = false;
    const startedAt = Date.now();

    const timer = setInterval(async () => {
      try {
        const fresh = await getBill(activeId);
        if (cancelled) return;
        setActive(fresh);
        if (fresh.status !== "processing") {
          clearInterval(timer);
          refreshList();
        }
      } catch (e) {
        if (cancelled) return;
        clearInterval(timer);
        fail(e, "Lost contact while reading the bill. Open it from the list below to check again.", setError);
      }
      if (Date.now() - startedAt > GIVE_UP_AFTER_MS) {
        clearInterval(timer);
        if (!cancelled) setError("This is taking longer than expected. Open the bill from the list below to check again.");
      }
    }, POLL_EVERY_MS);

    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [activeId, activeStatus, fail, refreshList]);

  const handleUpload = async (file: File) => {
    const problem = validateBillFile(file);
    if (problem) {
      setError(problem);
      return;
    }
    setUploading(true);
    setError(null);
    setSaveError(null);
    setNotice(null);
    setSaved(null);
    try {
      const bill = await uploadBill(file);
      setActive(bill);
      if (bill.duplicate) setNotice("You already uploaded this bill, so the earlier result is shown.");
      await refreshList();
    } catch (e) {
      fail(e, "Upload failed. Please try again.", setError);
    } finally {
      setUploading(false);
    }
  };

  const open = (bill: Bill) => {
    setError(null);
    setSaveError(null);
    setNotice(null);
    setSaved(null);
    setActive(bill);
  };

  const handleConfirm = async (payload: BillConfirmPayload) => {
    if (!active) return;
    setSaving(true);
    setSaveError(null);
    try {
      const result = await confirmBill(active.id, payload);
      setSaved(result.created);
      setActive(null);
      await refreshList();
    } catch (e) {
      fail(e, "Could not save the expenses. Nothing was saved.", setSaveError);
    } finally {
      setSaving(false);
    }
  };

  const remove = async (id: number) => {
    try {
      await deleteBill(id);
      if (active?.id === id) setActive(null);
      setBills((current) => current.filter((bill) => bill.id !== id));
    } catch (e) {
      fail(e, "Delete failed.", setError);
    }
  };

  const discardActive = () => {
    if (active) remove(active.id);
  };

  return (
    <AuthenticatedLayout title="Bill Scanner">
      <p style={{ fontSize: 13, color: "#475569", margin: "0 0 6px", lineHeight: 1.6 }}>
        Upload a bill: a PDF, a photo, a screenshot or a handwritten bill. VaultAI reads it, you check the details, and nothing is saved until you confirm.
      </p>
      <p style={{ fontSize: 12, color: "#475569", margin: "0 0 24px", lineHeight: 1.6 }}>
        🔒 Your file is never stored. A PDF with its own text is read on our server. Photos and scans are sent to our AI provider (Groq) to be read, then discarded. Only the extracted details are kept, and you can delete them any time. Handwriting can be misread, so always check the amounts.
      </p>

      {saved !== null && (
        <div style={{ marginBottom: 20, padding: "12px 16px", background: "rgba(34,197,94,0.08)", border: "1px solid rgba(34,197,94,0.25)", borderRadius: 8, fontSize: 14, color: "#22C55E" }}>
          ✓ Saved {saved} expense{saved === 1 ? "" : "s"}.{" "}
          <Link href="/dashboard" style={{ color: "#22C55E", textDecoration: "underline" }}>See them on the Dashboard</Link>
        </div>
      )}

      {notice && (
        <div style={{ marginBottom: 20, padding: "10px 14px", background: "rgba(99,102,241,0.08)", border: "1px solid rgba(99,102,241,0.25)", borderRadius: 8, fontSize: 13, color: "#A5B4FC" }}>
          ℹ {notice}
        </div>
      )}

      {/* Review replaces the dropzone while a bill is being checked */}
      {active?.status === "ready" && active.draft ? (
        <BillReviewTable
          key={active.id}
          draft={active.draft}
          filename={active.original_filename}
          saving={saving}
          error={saveError}
          onConfirm={handleConfirm}
          onDiscard={discardActive}
        />
      ) : (
        <>
          {active?.status === "processing" ? (
            <ProgressCard filename={active.original_filename} />
          ) : (
            <UploadDropzone
              onUpload={handleUpload}
              uploading={uploading}
              error={error}
              accept={ACCEPT_ATTR}
              hint="PDF, JPG, PNG or WEBP, up to 8 MB and 3 pages"
              allowCamera
            />
          )}

          {active?.status === "failed" && (
            <div role="alert" style={{ marginTop: 16, padding: "12px 16px", background: "rgba(239,68,68,0.08)", border: "1px solid rgba(239,68,68,0.2)", borderRadius: 8, fontSize: 13, color: "#EF4444", lineHeight: 1.5 }}>
              <strong>This bill could not be read.</strong> {active.error ?? "Please try again with a clearer file."}
              <div style={{ marginTop: 10, display: "flex", gap: 10 }}>
                <button type="button" onClick={() => setActive(null)} style={ghostButton("#94A3B8", "#2E3248")}>Try another file</button>
                <button type="button" onClick={() => remove(active.id)} style={ghostButton("#EF4444", "rgba(239,68,68,0.3)")}>Delete</button>
              </div>
            </div>
          )}

          {active?.status === "processing" && error && (
            <div role="alert" style={{ marginTop: 12, fontSize: 13, color: "#F59E0B" }}>⚠ {error}</div>
          )}
        </>
      )}

      {/* History */}
      <div style={{ marginTop: 32 }}>
        <h2 style={{ fontSize: 14, fontWeight: 600, color: "#94A3B8", margin: "0 0 12px" }}>Your bills</h2>
        {loading ? (
          <div style={{ textAlign: "center", padding: 32, color: "#475569", fontSize: 13 }}>Loading...</div>
        ) : bills.length === 0 ? (
          <EmptyState title="No bills yet" description="Upload your first bill above. It appears here once it has been read." />
        ) : (
          <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
            {bills.map((bill) => {
              const style = STATUS_STYLE[bill.status];
              return (
                <div
                  key={bill.id}
                  style={{ display: "flex", alignItems: "center", justifyContent: "space-between", gap: 12, padding: "14px 18px", background: "#1A1D27", border: "1px solid #2E3248", borderRadius: 10 }}
                >
                  <div style={{ flex: 1, minWidth: 0 }}>
                    <p style={{ fontSize: 14, fontWeight: 500, color: "#F1F5F9", margin: "0 0 6px", overflow: "hidden", textOverflow: "ellipsis", whiteSpace: "nowrap" }}>
                      {bill.draft?.merchant || bill.original_filename}
                    </p>
                    <div style={{ display: "flex", alignItems: "center", gap: 10, flexWrap: "wrap" }}>
                      <span style={{ fontSize: 11, padding: "2px 8px", borderRadius: 99, fontWeight: 500, background: style.bg, color: style.color }}>
                        {style.label}
                      </span>
                      {bill.draft?.total != null && (
                        <span style={{ fontSize: 12, color: "#94A3B8" }}>{formatRupees(bill.draft.total)}</span>
                      )}
                      {bill.created_at && (
                        <span style={{ fontSize: 11, color: "#475569" }}>{parseServerDate(bill.created_at).toLocaleString()}</span>
                      )}
                      {bill.status === "failed" && bill.error && (
                        <span style={{ fontSize: 11, color: "#EF4444" }}>{bill.error}</span>
                      )}
                    </div>
                  </div>
                  <div style={{ display: "flex", gap: 8 }}>
                    {(bill.status === "ready" || bill.status === "processing") && (
                      <button type="button" onClick={() => open(bill)} style={ghostButton("#6366F1", "rgba(99,102,241,0.4)")}>
                        {bill.status === "ready" ? "Review" : "View"}
                      </button>
                    )}
                    <button
                      type="button"
                      onClick={() => {
                        if (window.confirm("Delete this bill record? Expenses you already saved from it are kept.")) remove(bill.id);
                      }}
                      style={ghostButton("#EF4444", "rgba(239,68,68,0.3)")}
                    >
                      Delete
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </AuthenticatedLayout>
  );
}

function ghostButton(color: string, border: string): React.CSSProperties {
  return { padding: "6px 14px", borderRadius: 8, fontSize: 13, color, background: "transparent", border: `1px solid ${border}`, cursor: "pointer" };
}

function ProgressCard({ filename }: { filename: string }) {
  return (
    <div style={{ padding: "36px 20px", background: "#1A1D27", border: "1px solid #2E3248", borderRadius: 12, textAlign: "center" }}>
      <div style={{ fontSize: 26, marginBottom: 10 }}>⏳</div>
      <p style={{ margin: "0 0 6px", fontSize: 15, fontWeight: 600, color: "#F1F5F9" }}>Reading your bill…</p>
      <p style={{ margin: 0, fontSize: 13, color: "#94A3B8" }}>
        {filename} · this usually takes 5–30 seconds. You can stay on this page.
      </p>
    </div>
  );
}
