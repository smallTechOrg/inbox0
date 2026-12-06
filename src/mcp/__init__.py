"""inbox0's MCP server (spec/capabilities/mcp-server.md): hand-rolled JSON-RPC
over `POST /mcp` (`server.router`). This package intentionally shadows the PyPI
`mcp` package, which inbox0 does not use (pythonpath is `src`)."""
