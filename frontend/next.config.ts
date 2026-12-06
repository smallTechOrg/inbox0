import type { NextConfig } from 'next'

/**
 * The dashboard runs on :3000 (`pnpm --dir frontend dev`) and the FastAPI
 * backend on :8001 (spec/roadmap.md "How the user tests it"). Every `/api`,
 * `/auth` and `/mcp` path is proxied so the browser stays same-origin — the session
 * cookie and the SSE feed both ride the proxy with zero CORS configuration.
 */
const API_ORIGIN = process.env.API_ORIGIN ?? 'http://localhost:8001'

const config: NextConfig = {
  // Finding a month's invoices across several mailboxes can take a minute; the dev/start
  // proxy's default 30 s timeout cut it off with a 500 (socket hang up).
  experimental: { proxyTimeout: 300_000 },
  async rewrites() {
    return [
      { source: '/api/:path*', destination: `${API_ORIGIN}/api/:path*` },
      { source: '/auth/:path*', destination: `${API_ORIGIN}/auth/:path*` },
      // Phase 4: the MCP endpoint rides the same origin (hosted single-origin deploys).
      { source: '/mcp', destination: `${API_ORIGIN}/mcp` },
      { source: '/mcp/:path*', destination: `${API_ORIGIN}/mcp/:path*` },
    ]
  },
}

export default config
