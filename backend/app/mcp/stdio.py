"""Run the VaultAI MCP server over stdio, for local MCP clients (Claude Desktop, the MCP Inspector).

    cd backend
    set VAULTAI_TOKEN=vat_...        (a token from Settings > Tokens)
    python -m app.mcp.stdio

It uses the database in backend/.env (DATABASE_URL). The token is checked on every call, so revoking it
stops this process from reading data at its next call. stdout carries the protocol: log to stderr only.
"""
from __future__ import annotations

import logging
import os
import sys

from app.mcp.gateway import STDIO_TOKEN_ENV
from app.mcp.server import build_server


def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr)
    if not os.getenv(STDIO_TOKEN_ENV):
        print(f"{STDIO_TOKEN_ENV} is not set: every tool call will be refused.", file=sys.stderr)
    build_server().run("stdio")


if __name__ == "__main__":
    main()
