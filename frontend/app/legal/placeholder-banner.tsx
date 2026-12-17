import LegalVersion from "@/components/legal-version";

export default function PlaceholderBanner() {
  return (
    <div role="note" className="placeholder-banner">
      <strong>Development placeholder, not a legal agreement.</strong> This text exists only so the onboarding flow can
      be built and tested. It has not been reviewed by a lawyer and must be replaced before any real users sign up.
      Version: <LegalVersion />
    </div>
  );
}
