"""Entity extraction (spaCy NER) and conservative known-brand matching.

Two extraction methods, both stored with character offsets into the article's stored (already
normalized) `title` / `summary`, so `field[start:end] == name` always holds:

* `spacy_ner`: pretrained NER; only ORG -> organization and PRODUCT -> product are kept.
  Unknown organizations are stored as `unresolved` mentions (future brand discovery); nothing
  is ever auto-created in the brand registry.
* `known_brand_matcher`: spaCy PhraseMatcher over the names and aliases of ACTIVE registry brands.
  Matches are whole tokens only (no substrings: "boats", "Zivameish" never match), then filtered
  by a per-form case policy (below), then overlapping matches keep the longest span.

Case policy (avoids generic-word false positives such as "boat" vs the brand "boAt"):
  * distinctive casing (an uppercase letter after a lowercase one inside a word: "boAt",
    "iPhone"): the mention's letters must match the registered spelling exactly.
  * single word otherwise ("Mamaearth", "Zivame"): registered spelling or ALL CAPS.
  * several words ("Mama Earth"): case-insensitive (the phrase itself is distinctive).

Resolution against the registry uses `app.normalization.normalize_name` (the registry's own
normalizer) plus the case policy. One brand -> `linked`; several brands -> `ambiguous` (candidate
ids kept, no link); none -> `unresolved`. No confidence scores are stored: neither method yields
calibrated probabilities.
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field

from spacy.language import Language
from spacy.matcher import PhraseMatcher
from spacy.tokens import Span
from spacy.util import filter_spans
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Brand, BrandAlias
from app.normalization import normalize_name

NER_LABELS = {"ORG": "organization", "PRODUCT": "product"}
# Phase 15E: the small NER model often labels brand names as people or places ("Lifestyle’s latest sale campaign"
# -> PERSON). Such a span is kept as an organization mention only when a possessive commercial phrase follows it;
# the brand-discovery policy (15A) still decides whether it is a brand (persons, generic words, publishers...).
MISLABELLED = {"PERSON", "NORP", "FAC", "WORK_OF_ART"}  # not places: "Mumbai’s new stores" is about a city
COMMERCIAL_POSSESSIVE = re.compile(
    r"^(?:'s|’s)\s+(?:[\w-]+\s+){0,3}?(?:campaigns?|ad campaigns?|ads?|ad films?|tvcs?|commercials?|collections?|"
    r"sale|sales event|stores?|outlets?|products?|range|tagline|mascot|"  # no "ambassador": X’s ambassador may be X
    r"festive offers?|offers?|menu|app)\b", re.IGNORECASE)
MAX_MENTION_CHARS = 200


def _alnum(text: str) -> str:
    return "".join(ch for ch in text if ch.isalnum())


def case_policy(form: str) -> str:
    for word in form.split():
        letters = [ch for ch in word if ch.isalpha()]
        if any(a.islower() and b.isupper() for a, b in zip(letters, letters[1:], strict=False)):
            return "exact_case"
    return "case_insensitive" if len(normalize_name(form).split()) > 1 else "case_or_upper"


@dataclass(frozen=True)
class SurfaceForm:
    brand_id: uuid.UUID
    text: str
    normalized: str
    kind: str  # "name" | "alias"
    policy: str

    def accepts(self, mention: str) -> bool:
        if normalize_name(mention) != self.normalized:
            return False
        if self.policy == "case_insensitive":
            return True
        got, want = _alnum(mention), _alnum(self.text)
        if self.policy == "exact_case":
            return got == want
        return got in (want, want.upper())


@dataclass(frozen=True)
class Resolution:
    resolution: str  # linked | ambiguous | unresolved
    brand_id: uuid.UUID | None = None
    link_method: str | None = None  # exact_name | alias
    candidate_brand_ids: tuple[uuid.UUID, ...] | None = None


class BrandLexicon:
    """Names and aliases of active brands. Rebuilt per batch so registry edits apply quickly."""

    def __init__(self, forms: Iterable[SurfaceForm]) -> None:
        self.forms = list(forms)
        self._by_normalized: dict[str, list[SurfaceForm]] = defaultdict(list)
        for form in self.forms:
            if form.normalized:
                self._by_normalized[form.normalized].append(form)

    @classmethod
    def load(cls, session: Session) -> BrandLexicon:
        forms: list[SurfaceForm] = []
        for brand_id, name in session.execute(select(Brand.id, Brand.name).where(Brand.is_active)):
            forms.append(SurfaceForm(brand_id, name, normalize_name(name), "name", case_policy(name)))
        rows = session.execute(
            select(BrandAlias.brand_id, BrandAlias.alias).join(Brand, Brand.id == BrandAlias.brand_id).where(Brand.is_active)
        )
        for brand_id, alias in rows:
            forms.append(SurfaceForm(brand_id, alias, normalize_name(alias), "alias", case_policy(alias)))
        return cls(forms)

    def resolve(self, mention: str) -> Resolution:
        accepted = [f for f in self._by_normalized.get(normalize_name(mention), []) if f.accepts(mention)]
        brands = sorted({f.brand_id for f in accepted}, key=str)
        if not brands:
            return Resolution("unresolved")
        if len(brands) > 1:
            return Resolution("ambiguous", candidate_brand_ids=tuple(brands))
        method = "exact_name" if any(f.kind == "name" for f in accepted) else "alias"
        return Resolution("linked", brand_id=brands[0], link_method=method)

    def phrase_matcher(self, nlp: Language) -> PhraseMatcher:
        matcher = PhraseMatcher(nlp.vocab, attr="LOWER")
        patterns = {f.text: nlp.make_doc(f.text) for f in self.forms if f.normalized}
        if patterns:
            matcher.add("KNOWN_BRAND", list(patterns.values()))
        return matcher


@dataclass(frozen=True)
class ExtractedEntity:
    name: str
    normalized_name: str
    entity_type: str  # organization | product | brand
    spacy_label: str | None
    source_field: str  # title | summary | content
    start_offset: int
    end_offset: int
    extraction_method: str  # spacy_ner | known_brand_matcher
    resolution: Resolution = field(default_factory=lambda: Resolution("unresolved"))

    @property
    def sort_key(self) -> tuple:
        return (self.source_field != "title", self.start_offset, self.end_offset, self.extraction_method,
                self.entity_type)


class EntityExtractor:
    """Wraps a loaded spaCy pipeline (loaded once per worker process)."""

    def __init__(self, nlp: Language) -> None:
        self.nlp = nlp
        meta = nlp.meta
        self.model_id = f"{meta.get('lang', 'xx')}_{meta.get('name', 'pipeline')}-{meta.get('version', '0')}"

    @classmethod
    def load(cls, model_name: str) -> EntityExtractor:
        import spacy

        # Only NER (and its tok2vec) are needed; the parser and lemmatizer are skipped for speed.
        return cls(spacy.load(model_name, exclude=["parser", "lemmatizer"]))

    def extract(self, title: str, summary: str | None, lexicon: BrandLexicon,
                matcher: PhraseMatcher | None = None) -> list[ExtractedEntity]:
        return self.extract_fields((("title", title), ("summary", summary)), lexicon, matcher)

    def extract_fields(self, fields, lexicon: BrandLexicon,
                       matcher: PhraseMatcher | None = None) -> list[ExtractedEntity]:
        """Mentions in (source_field, text) pairs; Phase 15C adds the 'content' field (extracted article text)."""
        matcher = matcher if matcher is not None else lexicon.phrase_matcher(self.nlp)
        found: list[ExtractedEntity] = []
        for source_field, text in fields:
            if not text or not text.strip():
                continue
            doc = self.nlp(text)
            for ent in doc.ents:
                entity_type = NER_LABELS.get(ent.label_)
                if entity_type is None and ent.label_ in MISLABELLED and \
                        COMMERCIAL_POSSESSIVE.match(text[ent.end_char:ent.end_char + 80]):
                    entity_type = "organization"
                if entity_type:
                    entity = self._entity(ent, source_field, entity_type, ent.label_, "spacy_ner", lexicon)
                    if entity:
                        found.append(entity)
            spans = [doc[start:end] for _, start, end in matcher(doc)]
            accepted = [s for s in spans if lexicon.resolve(s.text).resolution != "unresolved"]
            for span in filter_spans(accepted):  # longest non-overlapping
                entity = self._entity(span, source_field, "brand", None, "known_brand_matcher", lexicon)
                if entity:
                    found.append(entity)
        return sorted(set(found), key=lambda e: e.sort_key)

    @staticmethod
    def _entity(span: Span, source_field: str, entity_type: str, label: str | None, method: str,
                lexicon: BrandLexicon) -> ExtractedEntity | None:
        name = span.text
        normalized = normalize_name(name)
        if not normalized or len(name) > MAX_MENTION_CHARS:
            return None
        return ExtractedEntity(name=name, normalized_name=normalized, entity_type=entity_type, spacy_label=label,
                               source_field=source_field, start_offset=span.start_char, end_offset=span.end_char,
                               extraction_method=method, resolution=lexicon.resolve(name))
