"use client";

import { useRouter } from "next/navigation";
import { useCallback, useEffect, useState } from "react";

import { ApiError, apiFetch, homeFor, type User } from "@/lib/api";

/**
 * Loads the authenticated user and enforces where they may be:
 *  - "onboarded":        unauthenticated -> /login, incomplete onboarding -> /onboarding
 *  - "needs-onboarding": unauthenticated -> /login, completed onboarding  -> /dashboard
 * Status stays "loading" until /api/users/me answers (and while redirecting), so pages
 * never render or redirect on stale/unknown state, which prevents redirect loops.
 */
export type SessionState =
  | { status: "loading" }
  | { status: "ready"; user: User }
  | { status: "error"; message: string };

export function useSession(gate: "onboarded" | "needs-onboarding") {
  const router = useRouter();
  const [state, setState] = useState<SessionState>({ status: "loading" });

  useEffect(() => {
    let cancelled = false;
    apiFetch<User>("/users/me")
      .then((user) => {
        if (cancelled) return;
        const home = homeFor(user);
        const allowed = gate === "onboarded" ? "/dashboard" : "/onboarding";
        if (home !== allowed) router.replace(home);
        else setState({ status: "ready", user });
      })
      .catch((err: unknown) => {
        if (cancelled) return;
        if (err instanceof ApiError && err.status === 401) router.replace("/login");
        else setState({ status: "error", message: err instanceof Error ? err.message : "Could not load your account." });
      });
    return () => {
      cancelled = true;
    };
  }, [gate, router]);

  /** Re-fetch /users/me (e.g. after completing onboarding). */
  const refresh = useCallback(async (): Promise<User> => {
    const user = await apiFetch<User>("/users/me");
    setState({ status: "ready", user });
    return user;
  }, []);

  return { state, refresh };
}
