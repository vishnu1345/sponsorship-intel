import type { Metadata } from "next";
import { Suspense } from "react";

import UnsubscribeForm from "./unsubscribe-form";

export const metadata: Metadata = { title: "Unsubscribe · Sponsorship Intel", robots: { index: false } };

export default function UnsubscribePage() {
  return (
    <main className="auth-page">
      <h1>Unsubscribe from digest emails</h1>
      <Suspense fallback={<p>Loading…</p>}>
        <UnsubscribeForm />
      </Suspense>
    </main>
  );
}
