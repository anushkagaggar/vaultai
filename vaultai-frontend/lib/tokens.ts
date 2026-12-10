// V9: personal access tokens for MCP clients (Claude Desktop, the MCP Inspector).
// Backend: backend/app/routes/tokens.py. The full token is returned ONLY by createToken.
import { apiFetch } from "./backend";

export type TokenStatus = "active" | "expired" | "revoked";

export interface ApiToken {
  id: number;
  name: string;
  prefix: string;            // "vat_" + 8 characters, to recognise the token
  scopes: string[];          // ["read"] or ["read", "write"]
  created_at: string;        // naive UTC from the backend (no "Z")
  last_used_at: string | null;
  expires_at: string;
  revoked_at: string | null;
  status: TokenStatus;
}

export interface CreatedToken extends ApiToken {
  token: string;             // shown once
}

export const MAX_EXPIRY_DAYS = 90;

export function listTokens(): Promise<ApiToken[]> {
  return apiFetch("/tokens");
}

export function createToken(data: { name: string; write: boolean; expires_in_days: number }): Promise<CreatedToken> {
  return apiFetch("/tokens", { method: "POST", body: JSON.stringify(data) });
}

export function revokeToken(id: number): Promise<null> {
  return apiFetch(`/tokens/${id}`, { method: "DELETE" });
}

/** The backend sends naive UTC timestamps; read them as UTC, show them in local time. */
export function utcDate(value: string | null): Date | null {
  if (!value) return null;
  return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(value) ? value : `${value}Z`);
}

/** Where MCP clients connect (the trailing slash matters: /mcp redirects). */
export function mcpUrl(): string {
  return `${(process.env.NEXT_PUBLIC_API_URL || "").replace(/\/+$/, "")}/mcp/`;
}
