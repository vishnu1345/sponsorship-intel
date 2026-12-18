import type { Metadata } from "next";

import Jobs from "./jobs";

export const metadata: Metadata = { title: "Jobs · Admin · Sponsorship Intel" };

export default function JobsPage() {
  return (
    <main className="dash-page">
      <Jobs />
    </main>
  );
}
