import type { NextConfig } from "next";

// Server-side only: never exposed to the browser (no NEXT_PUBLIC_ prefix).
// In Docker Compose this is http://backend:8000 (service-name DNS).
// Note: `next dev` reads it at server start; `next build` bakes the
// rewrite destination into the build output, so set it at build time too.
const backendUrl = (process.env.BACKEND_URL ?? "http://localhost:8000").replace(/\/+$/, "");

const nextConfig: NextConfig = {
  cacheComponents: true,
  partialPrefetching: true,
  async rewrites() {
    return [
      {
        // Browser -> Next.js (/api/*) -> FastAPI (/*)
        source: "/api/:path*",
        destination: `${backendUrl}/:path*`,
      },
    ];
  },
};

export default nextConfig;
