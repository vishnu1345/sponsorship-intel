"""Versioned embeddings (Phase 8): version registry, input construction for brands and niches,
backfill / re-embedding jobs, coverage, the query-embedding endpoint served by the processor and its client.

The model itself is loaded only where torch is installed (the `processor` image); everything that only
reads vectors (coverage, search) works in the API image too."""
