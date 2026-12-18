import type { Metadata } from "next";
import { Suspense } from "react";

import LoginForm from "./login-form";

export const metadata: Metadata = { title: "Log in · Sponsorship Intel" };

export default function LoginPage() {
  return (
    <main className="auth-shell">
      <aside className="auth-aside" aria-hidden="false">
        <p className="auth-logo">Sponsorship Intel</p>
        <h2>Brands are already looking for creators like you. Go get them.</h2>
        <ul className="auth-points">
          <li><strong>Ranked for you.</strong> Every opportunity is scored against your niche and audience.</li>
          <li><strong>Evidence, not guesses.</strong> Each one links to the news behind it.</li>
          <li><strong>Your pipeline.</strong> Track outreach and draft pitches in one place.</li>
        </ul>
        <p className="hint">Scores are ranking indicators, not promises of sponsorship.</p>
      </aside>
      <div className="auth-page">
      <h1>Log in</h1>
      {/* useSearchParams() needs a Suspense boundary for static prerendering. */}
      <Suspense fallback={<p>Loading…</p>}>
        <LoginForm />
      </Suspense>
      </div>
    </main>
  );
}
