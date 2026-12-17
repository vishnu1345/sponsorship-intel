"""Per-run memory of what tools actually returned. The model can only cite refs issued here,
and the application verifies quotes against the text recorded here, so article ids, URLs,
dates and excerpts cannot be invented."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime


@dataclass
class EvidenceRecord:
    ref: str
    kind: str  # stored_article | webpage | search_result
    url: str
    normalized_url: str
    title: str
    text: str  # full retrieved text used for verification (never sent whole to the model)
    retrieved_at: datetime
    tool_sequence: int
    published_at: datetime | None = None
    article_id: uuid.UUID | None = None
    source_id: uuid.UUID | None = None
    tool_call_id: uuid.UUID | None = None


@dataclass
class RunLedger:
    evidence: dict[str, EvidenceRecord] = field(default_factory=dict)
    by_key: dict[tuple[str, str], str] = field(default_factory=dict)
    counters: dict[str, int] = field(default_factory=lambda: {"A": 0, "W": 0, "S": 0})
    allowed_fetch_urls: set[str] = field(default_factory=set)  # normalized URLs tools returned
    seen_brand_ids: set[uuid.UUID] = field(default_factory=set)
    seen_event_ids: set[uuid.UUID] = field(default_factory=set)
    seen_source_ids: set[uuid.UUID] = field(default_factory=set)

    def add(self, prefix: str, key: str, **values) -> EvidenceRecord:
        existing = self.by_key.get((prefix, key))
        if existing:
            return self.evidence[existing]
        self.counters[prefix] += 1
        ref = f"{prefix}{self.counters[prefix]}"
        record = EvidenceRecord(ref=ref, **values)
        self.evidence[ref] = record
        self.by_key[(prefix, key)] = ref
        self.allowed_fetch_urls.add(record.normalized_url)
        return record

    def attach_tool_call(self, sequence: int, tool_call_id: uuid.UUID) -> None:
        for record in self.evidence.values():
            if record.tool_sequence == sequence and record.tool_call_id is None:
                record.tool_call_id = tool_call_id
