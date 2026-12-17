import type { Metadata } from "next";
import Link from "next/link";

import PlaceholderBanner from "../placeholder-banner";

export const metadata: Metadata = { title: "Terms (development placeholder) · Sponsorship Intel" };

export default function TermsPage() {
  return (
    <main className="auth-page legal">
      <h1>Terms of Service: development placeholder</h1>
      <PlaceholderBanner />
      <h2>What this placeholder covers</h2>
      <ul>
        <li>You are using a pre-release development build of Sponsorship Intel for testing.</li>
        <li>Profile details you enter (display name, categories, Instagram username, follower count) are self-reported
          and are not verified.</li>
        <li>The service may change, lose data or be unavailable at any time.</li>
      </ul>
      <h2>What accepting does not cover</h2>
      <p>
        Accepting these terms is <strong>not</strong> permission to connect or access your social media accounts, to send
        outreach or messages on your behalf, or to process personal data for unrelated purposes. Each of those will
        require a separate, explicit permission in a future version.
      </p>
      <p>
        See also the <Link href="/legal/privacy">privacy notice (placeholder)</Link>.
      </p>
    </main>
  );
}
