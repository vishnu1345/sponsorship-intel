import type { Metadata } from "next";

import HealthAdmin from "./health";

export const metadata: Metadata = { title: "Source health · Admin · Sponsorship Intel" };

export default function Page() {
  return (
    <main className="dash-page">
      <HealthAdmin />
    </main>
  );
}
