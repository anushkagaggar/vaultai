"use client";

// V9: create, list and revoke personal access tokens for MCP clients.
// The full token is shown once, right after it is created; the backend keeps only its hash.

import { useEffect, useState } from "react";
import { useRouter } from "next/navigation";
import AuthenticatedLayout from "../../components/Authenticatedlayout";
import { EmptyState } from "../../components/EmptyState";
import { ApiError } from "../../../lib/backend";
import {
  ApiToken,
  CreatedToken,
  MAX_EXPIRY_DAYS,
  createToken,
  listTokens,
  mcpUrl,
  revokeToken,
  utcDate,
} from "../../../lib/tokens";

const card: React.CSSProperties = {
  background: "#1A1D27",
  border: "1px solid #2E3248",
  borderRadius: 10,
  padding: "18px 20px",
};
const label: React.CSSProperties = { fontSize: 12, color: "#94A3B8", display: "block", marginBottom: 6 };
const input: React.CSSProperties = {
  width: "100%",
  padding: "8px 10px",
  borderRadius: 8,
  border: "1px solid #2E3248",
  background: "#0F1117",
  color: "#F1F5F9",
  fontSize: 14,
};
const button: React.CSSProperties = {
  padding: "8px 14px",
  borderRadius: 8,
  border: "none",
  background: "#6366F1",
  color: "white",
  fontSize: 13,
  fontWeight: 600,
  cursor: "pointer",
};
const ghost: React.CSSProperties = {
  ...button,
  background: "transparent",
  border: "1px solid #2E3248",
  color: "#94A3B8",
  fontWeight: 500,
};
const code: React.CSSProperties = {
  fontFamily: "ui-monospace, SFMono-Regular, Menlo, Consolas, monospace",
  fontSize: 12,
  color: "#E2E8F0",
  background: "#0F1117",
  border: "1px solid #2E3248",
  borderRadius: 6,
  padding: "8px 10px",
  wordBreak: "break-all",
};

const STATUS_STYLE: Record<string, { bg: string; fg: string }> = {
  active: { bg: "rgba(34,197,94,0.12)", fg: "#22C55E" },
  expired: { bg: "rgba(234,179,8,0.12)", fg: "#EAB308" },
  revoked: { bg: "rgba(71,85,105,0.2)", fg: "#94A3B8" },
};

function when(value: string | null): string {
  const d = utcDate(value);
  return d ? d.toLocaleString() : "never";
}

function CopyButton({ text }: { text: string }) {
  const [copied, setCopied] = useState(false);
  return (
    <button
      style={ghost}
      onClick={async () => {
        try {
          await navigator.clipboard.writeText(text);
          setCopied(true);
          setTimeout(() => setCopied(false), 1500);
        } catch {
          /* clipboard blocked: the text is still selectable */
        }
      }}
    >
      {copied ? "Copied" : "Copy"}
    </button>
  );
}

export default function TokensPage() {
  const router = useRouter();
  const [tokens, setTokens] = useState<ApiToken[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const [name, setName] = useState("");
  const [write, setWrite] = useState(false);
  const [days, setDays] = useState(30);
  const [creating, setCreating] = useState(false);
  const [created, setCreated] = useState<CreatedToken | null>(null);
  const [confirmRevoke, setConfirmRevoke] = useState<number | null>(null);

  function handleError(e: unknown, fallback: string) {
    if (e instanceof ApiError && e.status === 401) router.push("/auth");
    else setError(e instanceof ApiError ? e.detail : fallback);
  }

  async function load() {
    try {
      setTokens(await listTokens());
      setError(null);
    } catch (e) {
      handleError(e, "Failed to load tokens");
    } finally {
      setLoading(false);
    }
  }

  useEffect(() => {
    load();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);   // once, on mount

  async function onCreate(e: React.FormEvent) {
    e.preventDefault();
    if (!name.trim()) return;
    setCreating(true);
    setError(null);
    try {
      const token = await createToken({ name: name.trim(), write, expires_in_days: days });
      setCreated(token);
      setName("");
      setWrite(false);
      setDays(30);
      await load();
    } catch (e) {
      handleError(e, "Could not create the token");
    } finally {
      setCreating(false);
    }
  }

  async function onRevoke(id: number) {
    setConfirmRevoke(null);
    try {
      await revokeToken(id);
      if (created?.id === id) setCreated(null);
      await load();
    } catch (e) {
      handleError(e, "Could not revoke the token");
    }
  }

  return (
    <AuthenticatedLayout title="Tokens">
      <p style={{ fontSize: 13, color: "#94A3B8", margin: "0 0 20px", lineHeight: 1.6 }}>
        Tokens let AI apps such as Claude Desktop read your VaultAI data through MCP. A token acts as you, so treat it
        like a password: give it a short expiry, keep it read-only unless you need writes, and revoke it if it leaks.
      </p>

      {error && (
        <div style={{ ...card, borderColor: "rgba(239,68,68,0.4)", color: "#FCA5A5", fontSize: 13, marginBottom: 16 }}>
          {error}
        </div>
      )}

      {created && (
        <div style={{ ...card, borderColor: "rgba(99,102,241,0.6)", marginBottom: 20 }}>
          <p style={{ fontSize: 14, fontWeight: 600, color: "#F1F5F9", margin: "0 0 4px" }}>
            Token “{created.name}” created
          </p>
          <p style={{ fontSize: 12, color: "#FCD34D", margin: "0 0 10px" }}>
            Copy it now. It will not be shown again.
          </p>
          <div style={{ display: "flex", gap: 8, alignItems: "center" }}>
            <div style={{ ...code, flex: 1 }}>{created.token}</div>
            <CopyButton text={created.token} />
          </div>
          <div style={{ marginTop: 12, textAlign: "right" }}>
            <button style={ghost} onClick={() => setCreated(null)}>
              I have copied it
            </button>
          </div>
        </div>
      )}

      <form onSubmit={onCreate} style={{ ...card, marginBottom: 20 }}>
        <p style={{ fontSize: 14, fontWeight: 600, color: "#F1F5F9", margin: "0 0 14px" }}>New token</p>
        <div style={{ display: "grid", gridTemplateColumns: "2fr 1fr", gap: 14 }}>
          <div>
            <label style={label} htmlFor="token-name">Name</label>
            <input
              id="token-name"
              style={input}
              value={name}
              maxLength={60}
              placeholder="e.g. Claude Desktop"
              onChange={(e) => setName(e.target.value)}
            />
          </div>
          <div>
            <label style={label} htmlFor="token-days">Expires after (days)</label>
            <input
              id="token-days"
              style={input}
              type="number"
              min={1}
              max={MAX_EXPIRY_DAYS}
              value={days}
              onChange={(e) => setDays(Math.min(MAX_EXPIRY_DAYS, Math.max(1, Number(e.target.value) || 1)))}
            />
          </div>
        </div>
        <label style={{ display: "flex", alignItems: "center", gap: 8, marginTop: 14, fontSize: 13, color: "#CBD5E1" }}>
          <input type="checkbox" checked={write} onChange={(e) => setWrite(e.target.checked)} />
          Allow changes (write). Leave off unless you need the AI app to add or edit expenses.
        </label>
        <div style={{ marginTop: 14, textAlign: "right" }}>
          <button type="submit" style={{ ...button, opacity: creating || !name.trim() ? 0.6 : 1 }} disabled={creating || !name.trim()}>
            {creating ? "Creating..." : "Create token"}
          </button>
        </div>
      </form>

      {loading ? (
        <div style={{ textAlign: "center", padding: 40, color: "#475569", fontSize: 13 }}>Loading tokens...</div>
      ) : tokens.length === 0 ? (
        <EmptyState title="No tokens yet" description="Create a token above to connect an MCP client." />
      ) : (
        <div style={{ display: "flex", flexDirection: "column", gap: 10, marginBottom: 24 }}>
          {tokens.map((t) => {
            const s = STATUS_STYLE[t.status];
            return (
              <div key={t.id} style={{ ...card, display: "flex", alignItems: "center", gap: 16 }}>
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div style={{ display: "flex", alignItems: "center", gap: 10, marginBottom: 6, flexWrap: "wrap" }}>
                    <span style={{ fontSize: 14, fontWeight: 500, color: "#F1F5F9" }}>{t.name}</span>
                    <span style={{ ...code, padding: "1px 6px", fontSize: 11 }}>{t.prefix}…</span>
                    <span style={{ fontSize: 11, padding: "2px 8px", borderRadius: 99, background: s.bg, color: s.fg }}>
                      {t.status}
                    </span>
                    <span style={{ fontSize: 11, color: t.scopes.includes("write") ? "#FCD34D" : "#94A3B8" }}>
                      {t.scopes.includes("write") ? "read + write" : "read only"}
                    </span>
                  </div>
                  <span style={{ fontSize: 11, color: "#64748B" }}>
                    created {when(t.created_at)} · last used {when(t.last_used_at)} ·{" "}
                    {t.status === "revoked" ? `revoked ${when(t.revoked_at)}` : `expires ${when(t.expires_at)}`}
                  </span>
                </div>
                {t.status === "active" &&
                  (confirmRevoke === t.id ? (
                    <div style={{ display: "flex", gap: 6, alignItems: "center" }}>
                      <span style={{ fontSize: 12, color: "#FCA5A5" }}>Revoke?</span>
                      <button style={{ ...button, background: "#EF4444" }} onClick={() => onRevoke(t.id)}>
                        Yes, revoke
                      </button>
                      <button style={ghost} onClick={() => setConfirmRevoke(null)}>
                        Cancel
                      </button>
                    </div>
                  ) : (
                    <button style={ghost} onClick={() => setConfirmRevoke(t.id)}>
                      Revoke
                    </button>
                  ))}
              </div>
            );
          })}
        </div>
      )}

      <div style={card}>
        <p style={{ fontSize: 14, fontWeight: 600, color: "#F1F5F9", margin: "0 0 10px" }}>Connecting a client</p>
        <p style={{ fontSize: 12, color: "#94A3B8", margin: "0 0 6px" }}>MCP server URL (Streamable HTTP):</p>
        <div style={{ display: "flex", gap: 8, alignItems: "center", marginBottom: 10 }}>
          <div style={{ ...code, flex: 1 }}>{mcpUrl()}</div>
          <CopyButton text={mcpUrl()} />
        </div>
        <p style={{ fontSize: 12, color: "#94A3B8", margin: 0, lineHeight: 1.6 }}>
          Send the token in the header <span style={{ ...code, padding: "1px 6px" }}>Authorization: Bearer vat_…</span>.
          Revoking a token stops access at the client&apos;s next request.
        </p>
      </div>
    </AuthenticatedLayout>
  );
}
