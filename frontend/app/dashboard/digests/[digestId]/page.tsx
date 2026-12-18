import type { Metadata } from "next";
import { Suspense } from "react";

import DigestDetailView from "./digest-detail";

export const metadata: Metadata = { title: "Digest · Sponsorship Intel" };

export default function DigestPage() {
  return (
    <main className="dash-page">
      <Suspense fallback={<p>Loading digest…</p>}>
        <DigestDetailView />
      </Suspense>
    </main>
  );
}
