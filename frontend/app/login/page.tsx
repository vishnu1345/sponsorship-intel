import type { Metadata } from "next";
import { Suspense } from "react";

import LoginForm from "./login-form";

export const metadata: Metadata = { title: "Log in · Sponsorship Intel" };

export default function LoginPage() {
  return (
    <main className="auth-page">
      <h1>Log in</h1>
      {/* useSearchParams() needs a Suspense boundary for static prerendering. */}
      <Suspense fallback={<p>Loading…</p>}>
        <LoginForm />
      </Suspense>
    </main>
  );
}
