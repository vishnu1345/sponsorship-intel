"""Centralized creator category taxonomy.

Stable identifiers are stored in the database (`creator_profiles.categories`); labels are
display-only and may change. To extend: append a new entry. Never rename or delete an id
that may already be stored; deprecate it instead (and migrate data first).
"""

from typing import Final, NamedTuple


class Category(NamedTuple):
    id: str
    label: str


CATEGORIES: Final[tuple[Category, ...]] = (
    Category("technology", "Technology"),
    Category("fashion", "Fashion"),
    Category("beauty", "Beauty"),
    Category("fitness", "Fitness"),
    Category("gaming", "Gaming"),
    Category("finance", "Finance"),
    Category("education", "Education"),
    Category("food", "Food"),
    Category("travel", "Travel"),
    Category("lifestyle", "Lifestyle"),
    Category("entertainment", "Entertainment"),
    Category("automotive", "Automotive"),
    Category("sports", "Sports"),
    Category("photography", "Photography"),
    Category("parenting", "Parenting"),
    Category("health_wellness", "Health & Wellness"),
    Category("other", "Other"),
)

CATEGORY_IDS: Final[frozenset[str]] = frozenset(c.id for c in CATEGORIES)
