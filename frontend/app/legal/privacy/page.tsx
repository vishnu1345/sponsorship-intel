import type { Metadata } from "next";
import Link from "next/link";

import PlaceholderBanner from "../placeholder-banner";

export const metadata: Metadata = { title: "Privacy notice (development placeholder) · Sponsorship Intel" };

export default function PrivacyPage() {
  return (
    <main className="auth-page legal">
      <h1>Privacy notice: development placeholder</h1>
      <PlaceholderBanner />
      <h2>Data this development build stores</h2>
      <ul>
        <li>Account: email address, a password hash (never the password itself), and when you accepted which version of
          the terms.</li>
        <li>Creator profile: display name, content categories, Instagram username and follower count you typed in
          (self-reported, unverified).</li>
      </ul>
      <h2>What it does not do</h2>
      <ul>
        <li>It does not connect to Instagram or any social network, and never asks for social media passwords.</li>
        <li>It does not send messages or outreach on your behalf.</li>
        <li>It does not use paid third-party analytics or advertising services.</li>
      </ul>
      <p>
        See also the <Link href="/legal/terms">terms (placeholder)</Link>.
      </p>
    </main>
  );
}
