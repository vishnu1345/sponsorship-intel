import type { Metadata } from "next";

import Settings from "./settings";

export const metadata: Metadata = { title: "Settings · Sponsorship Intel" };

export default function SettingsPage() {
  return (
    <main className="dash-page">
      <Settings />
    </main>
  );
}
