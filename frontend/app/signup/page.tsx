import type { Metadata } from "next";

import SignupForm from "./signup-form";

export const metadata: Metadata = { title: "Sign up · Sponsorship Intel" };

export default function SignupPage() {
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
      <h1>Create your account</h1>
      <SignupForm />
      </div>
    </main>
  );
}
