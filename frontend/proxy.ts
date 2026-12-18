import { NextResponse, type NextRequest } from "next/server";

const AUTH_COOKIE = "si_access";
// (Phase 14: session administrators use /api/admin/* from the browser, authorized server-side per request.)
// The temporary admin API key is for operators calling the backend directly (published on
// 127.0.0.1 only). The browser-facing /api proxy refuses it, so the admin API is never
// reachable through the public frontend origin, even by someone holding the key.
// Proxy runs before next.config rewrites, so this check happens before forwarding.
const ADMIN_KEY_HEADER = "x-admin-api-key";

export function proxy(request: NextRequest) {
  const { pathname } = request.nextUrl;

  if (pathname === "/api" || pathname.startsWith("/api/")) {
    if (request.headers.has(ADMIN_KEY_HEADER)) {
      return NextResponse.json(
        { detail: "Administrative requests are not accepted through the web proxy" },
        { status: 403 },
      );
    }
    return NextResponse.next();
  }

  // Optimistic gate only: redirects visitors without an auth cookie away from private
  // pages (/dashboard, /admin, /onboarding) before rendering. Onboarding-status routing happens
  // client-side from /api/users/me (see lib/use-session.ts). The real check is the
  // backend (GET /api/users/me -> 401), which the dashboard also handles by redirecting.
  if (!request.cookies.has(AUTH_COOKIE)) {
    return NextResponse.redirect(new URL("/login", request.url));
  }
  return NextResponse.next();
}

export const config = {
  matcher: ["/dashboard/:path*", "/admin/:path*", "/onboarding/:path*", "/api", "/api/:path*"],
};
