import type { NextConfig } from 'next'

/**
 * The dashboard runs on :3000 (`pnpm --dir frontend dev`) and the FastAPI
 * backend on :8001 (spec/roadmap.md "How the user tests it"). Every `/api`,
 * `/auth`, `/mcp` and `/health` path is proxied so the browser stays same-origin — the session
 * cookie and the SSE feed both ride the proxy with zero CORS configuration.
 *
 * `API_ORIGIN` (default http://localhost:8001) is the backend the proxy targets. Rewrites are
 * resolved when the config loads: at `next dev` / `next start` time locally, but at BUILD time
 * for the standalone server — the Dockerfile builds with API_ORIGIN=http://127.0.0.1:8001.
 *
 * `NEXT_OUTPUT=standalone` (set only by the Dockerfile) emits `.next/standalone/server.js`, a
 * self-contained production server for the Cloud Run image; local dev/build is unchanged.
 */
const API_ORIGIN = process.env.API_ORIGIN ?? 'http://localhost:8001'
const STANDALONE = process.env.NEXT_OUTPUT === 'standalone'

const config: NextConfig = {
  ...(STANDALONE ? { output: 'standalone' as const } : {}),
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
      // smallTech agent standard § Health: public GET /health {status, version}.
      { source: '/health', destination: `${API_ORIGIN}/health` },
    ]
  },
}

export default config
