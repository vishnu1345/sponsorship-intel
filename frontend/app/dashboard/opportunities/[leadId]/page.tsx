import type { Metadata } from "next";
import { Suspense } from "react";

import LeadDetailView from "./lead-detail";

export const metadata: Metadata = { title: "Opportunity · Sponsorship Intel" };

export default function OpportunityPage() {
  return (
    <main className="dash-page">
      <Suspense fallback={<p>Loading opportunity…</p>}>
        <LeadDetailView />
      </Suspense>
    </main>
  );
}
