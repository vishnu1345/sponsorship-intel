import type { Metadata } from "next";

import SignalsAdmin from "./signals";

export const metadata: Metadata = { title: "Signals · Admin · Sponsorship Intel" };

export default function Page() {
  return (
    <main className="dash-page">
      <SignalsAdmin />
    </main>
  );
}
