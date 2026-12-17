import type { Metadata } from "next";

import OnboardingForm from "./onboarding-form";

export const metadata: Metadata = { title: "Set up your creator profile · Sponsorship Intel" };

export default function OnboardingPage() {
  return (
    <main className="auth-page">
      <h1>Set up your creator profile</h1>
      <OnboardingForm />
    </main>
  );
}
