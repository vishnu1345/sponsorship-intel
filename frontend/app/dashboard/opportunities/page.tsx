import type { Metadata } from "next";
import { Suspense } from "react";

import Opportunities from "../opportunities";

export const metadata: Metadata = { title: "Opportunities · Sponsorship Intel" };

export default function OpportunitiesPage() {
  return (
    <main className="dash-page">
      <Suspense fallback={<p role="status">Loading…</p>}>
        <Opportunities />
      </Suspense>
    </main>
  );
}
