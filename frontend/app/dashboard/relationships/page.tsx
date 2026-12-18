import type { Metadata } from "next";
import { Suspense } from "react";

import Relationships from "./relationships";

export const metadata: Metadata = { title: "Relationships · Sponsorship Intel" };

export default function RelationshipsPage() {
  return (
    <main className="dash-page">
      <Suspense fallback={<p role="status">Loading…</p>}>
        <Relationships />
      </Suspense>
    </main>
  );
}
