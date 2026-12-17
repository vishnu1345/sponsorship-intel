"use client";

import { useState } from "react";

/** Placeholder only: no OAuth, no password collection, no scraping, no fake analytics. */
export default function InstagramConnectPlaceholder() {
  const [open, setOpen] = useState(false);
  return (
    <div className="ig-placeholder">
      <button type="button" className="secondary" onClick={() => setOpen(true)} aria-expanded={open}>
        Connect Instagram (coming soon)
      </button>
      {open && (
        <p role="status" className="info-box">
          Verified Instagram connection isn&apos;t available yet. In a future phase you&apos;ll be able to connect a
          supported Instagram <strong>Business</strong> or <strong>Creator</strong> account through Meta&apos;s official
          APIs. Until then, your username and follower count are <strong>self-reported and unverified</strong>. We will
          never ask for your Instagram password.
        </p>
      )}
    </div>
  );
}
