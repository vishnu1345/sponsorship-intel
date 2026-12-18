"""Notification ELIGIBILITY only (Phase 9 sends nothing). Relevance and notification are separate: a recently
notified lead keeps its score and stays in the creator's list; it is only excluded from notification-eligible
results during the cooldown. `last_notified_at` is written only by the Phase 11 digest worker
(app.notifications.service, after a qualifying delivery) or by explicitly labelled test fixtures; never by matching,
scoring or viewing."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import and_, or_

from app.matching.config import DEFAULT_CONFIG, ScoringConfig
from app.models import Lead

NOTIFIABLE_STATUSES = ("active", "saved")


def is_notification_eligible(lead: Lead, now: datetime, cfg: ScoringConfig = DEFAULT_CONFIG) -> bool:
    n = cfg.notification
    if lead.status not in NOTIFIABLE_STATUSES or float(lead.score) < n.min_score:
        return False
    if not lead.score_breakdown.get("final", {}).get("eligible", False):
        return False
    return lead.last_notified_at is None or lead.last_notified_at <= now - timedelta(days=n.cooldown_days)


def notification_eligible_clause(now: datetime, cfg: ScoringConfig = DEFAULT_CONFIG):
    n = cfg.notification
    return and_(Lead.status.in_(NOTIFIABLE_STATUSES), Lead.score >= n.min_score,
                Lead.score_breakdown["final"]["eligible"].as_boolean().is_(True),
                or_(Lead.last_notified_at.is_(None), Lead.last_notified_at <= now - timedelta(days=n.cooldown_days)))
