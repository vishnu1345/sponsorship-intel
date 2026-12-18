import type { Metadata } from "next";

import NotificationSettings from "./settings";

export const metadata: Metadata = { title: "Notification settings · Sponsorship Intel" };

export default function NotificationSettingsPage() {
  return (
    <main className="dash-page">
      <h1>Notification settings</h1>
      <NotificationSettings />
    </main>
  );
}
