import HealthStatus from "./health-status";

export default function Home() {
  return (
    <main style={{ padding: "3rem 1.5rem", maxWidth: 640, margin: "0 auto" }}>
      <h1>Sponsorship Intel</h1>
      <p>Development stack check: browser → Next.js <code>/api/health</code> → FastAPI <code>/health</code>.</p>
      <HealthStatus />
    </main>
  );
}
