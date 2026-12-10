"""MCP gateway (V9): VaultAI's data tools for MCP clients such as Claude Desktop.

    server.py   build_server(): the FastMCP server, its tools, resource and prompt
    gateway.py  call(): auth, scope, rate limit, read-only run, output safety, audit, metrics
    safety.py   control-character stripping, output size cap, argument hashing
    deps.py     database engine (and a fixed date for tests)
    stdio.py    `python -m app.mcp.stdio`, for local clients; token in VAULTAI_TOKEN

HTTP: app.main mounts the server at /mcp/ behind app.middleware.mcp_auth.McpAuthMiddleware.
"""
