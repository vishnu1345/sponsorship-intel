import type { Metadata } from "next";

import SignupForm from "./signup-form";

export const metadata: Metadata = { title: "Sign up · Sponsorship Intel" };

export default function SignupPage() {
  return (
    <main className="auth-page">
      <h1>Create your account</h1>
      <SignupForm />
    </main>
  );
}
