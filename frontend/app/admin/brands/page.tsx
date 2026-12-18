import type { Metadata } from "next";

import Brands from "./brands";

export const metadata: Metadata = { title: "Brands · Admin · Sponsorship Intel" };

export default function BrandsPage() {
  return (
    <main className="dash-page">
      <Brands />
    </main>
  );
}
