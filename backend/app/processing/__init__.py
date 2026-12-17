"""Article processing pipeline (Phase 6). Independent of the RSS crawler: it reads stored
articles and writes derived, evidence-backed records. Nothing here fetches URLs or calls paid or
remote inference APIs; models run locally on CPU.

Stages per claimed batch (model inference runs OUTSIDE any database transaction):
  claim (FOR UPDATE SKIP LOCKED)  ->  embed (local sentence-transformers)  ->  NER + known-brand
  matching (local spaCy)  ->  per article, one short transaction under a global advisory lock:
  embedding upsert, duplicate links, entities, brand links, event candidates, status=completed.

Article text is untrusted external data: it is only tokenized, embedded and pattern-matched.
Nothing in it is ever executed or interpreted as instructions.
"""
