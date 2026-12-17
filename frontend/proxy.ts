import { NextResponse, type NextRequest } from "next/server";

// Optimistic gate only: redirects visitors without an auth cookie away from private
// pages (/dashboard, /onboarding) before rendering. Onboarding-status routing happens
// client-side from /api/users/me (see lib/use-session.ts). The real check is the backend (GET /api/users/me -> 401),
// which the dashboard also handles by redirecting to /login.
const AUTH_COOKIE = "si_access";

export function proxy(request: NextRequest) {
  if (!request.cookies.has(AUTH_COOKIE)) {
    return NextResponse.redirect(new URL("/login", request.url));
  }
  return NextResponse.next();
}

export const config = {
  matcher: ["/dashboard/:path*", "/onboarding/:path*"],
};
