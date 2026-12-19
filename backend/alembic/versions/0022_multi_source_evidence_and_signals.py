"""Multi-source evidence, sponsorship signals, observed relationships and adapter state (MS1).

Additive only: new tables, no change to existing ones. Existing article/signal/event/lead data is mirrored
idempotently by app.evidence.legacy (worker stage / CLI), not by this migration.

Revision ID: 0022
Revises: 0021
Create Date: 2026-12-19 12:38:42.011884
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = '0022'
down_revision: str | None = '0021'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table('adapter_runs',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('adapter_key', sa.Text(), nullable=False),
    sa.Column('status', sa.Text(), server_default='running', nullable=False),
    sa.Column('started_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('finished_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('metrics', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('checkpoint_after', postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    sa.Column('error', sa.Text(), nullable=True),
    sa.CheckConstraint("status IN ('running', 'success', 'partial', 'failed', 'skipped')", name='ck_adapter_runs_status'),
    sa.PrimaryKeyConstraint('id')
    )
    op.create_index('ix_adapter_runs_adapter_started', 'adapter_runs', ['adapter_key', 'started_at'], unique=False)
    op.create_table('adapter_state',
    sa.Column('adapter_key', sa.Text(), nullable=False),
    sa.Column('enabled', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('disabled_reason', sa.Text(), nullable=True),
    sa.Column('checkpoint', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('quota_window_start', sa.DateTime(timezone=True), nullable=True),
    sa.Column('quota_used', sa.Integer(), server_default='0', nullable=False),
    sa.Column('consecutive_failures', sa.Integer(), server_default='0', nullable=False),
    sa.Column('next_attempt_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('lease_until', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_run_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('last_status', sa.Text(), nullable=True),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint('quota_used >= 0 AND consecutive_failures >= 0', name='ck_adapter_state_counters'),
    sa.PrimaryKeyConstraint('adapter_key')
    )
    op.create_table('observed_creators',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('is_synthetic', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('id', 'is_synthetic', name='uq_observed_creators_id_synthetic')
    )
    op.create_table('brand_creator_relationships',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('brand_id', sa.UUID(), nullable=False),
    sa.Column('observed_creator_id', sa.UUID(), nullable=False),
    sa.Column('is_synthetic', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('relationship_type', sa.Text(), nullable=False),
    sa.Column('compensation_type', sa.Text(), server_default='unknown', nullable=False),
    sa.Column('compensation_basis', sa.Text(), nullable=True),
    sa.Column('verification_status', sa.Text(), server_default='unverified', nullable=False),
    sa.Column('first_observed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_observed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('observation_count', sa.Integer(), server_default='1', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("compensation_basis IS NULL OR compensation_basis IN ('explicit_statement', 'disclosure_label', 'creator_reported')", name='ck_brand_creator_relationships_comp_basis'),
    sa.CheckConstraint("compensation_type <> 'paid' OR compensation_basis IS NOT NULL", name='ck_brand_creator_relationships_paid_basis'),
    sa.CheckConstraint("compensation_type IN ('paid', 'gifted', 'affiliate_commission', 'revenue_share', 'unspecified', 'unknown')", name='ck_brand_creator_relationships_comp'),
    sa.CheckConstraint("relationship_type IN ('sponsorship', 'gifted', 'affiliate', 'ambassador', 'other_collaboration')", name='ck_brand_creator_relationships_type'),
    sa.CheckConstraint("verification_status IN ('unverified', 'single_source', 'corroborated', 'confirmed', 'disputed')", name='ck_brand_creator_relationships_verif'),
    sa.CheckConstraint('observation_count >= 1 AND last_observed_at >= first_observed_at', name='ck_brand_creator_relationships_counters'),
    sa.ForeignKeyConstraint(['brand_id'], ['brands.id'], name='fk_brand_creator_relationships_brand', ondelete='RESTRICT'),
    sa.ForeignKeyConstraint(['observed_creator_id', 'is_synthetic'], ['observed_creators.id', 'observed_creators.is_synthetic'], name='fk_brand_creator_relationships_creator', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('brand_id', 'observed_creator_id', 'relationship_type', name='uq_brand_creator_relationships'),
    sa.UniqueConstraint('id', 'is_synthetic', name='uq_brand_creator_relationships_id_synthetic')
    )
    op.create_index('ix_brand_creator_relationships_creator', 'brand_creator_relationships', ['observed_creator_id'], unique=False)
    op.create_table('creator_platform_identities',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('observed_creator_id', sa.UUID(), nullable=False),
    sa.Column('is_synthetic', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('platform', sa.Text(), nullable=False),
    sa.Column('handle', sa.Text(), nullable=False),
    sa.Column('platform_account_id', sa.Text(), nullable=True),
    sa.Column('profile_url', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("handle ~ '^[a-z0-9._-]{1,60}$'", name='ck_creator_platform_identities_handle'),
    sa.CheckConstraint("platform IN ('instagram', 'youtube', 'tiktok', 'x', 'facebook', 'linkedin', 'website', 'other')", name='ck_creator_platform_identities_platform'),
    sa.ForeignKeyConstraint(['observed_creator_id', 'is_synthetic'], ['observed_creators.id', 'observed_creators.is_synthetic'], name='fk_creator_platform_identities_creator', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('platform', 'handle', name='uq_creator_platform_identities_handle'),
    sa.UniqueConstraint('platform', 'platform_account_id', name='uq_creator_platform_identities_account')
    )
    op.create_index('ix_creator_platform_identities_creator', 'creator_platform_identities', ['observed_creator_id'], unique=False)
    op.create_table('sponsorship_signals',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('signal_type', sa.Text(), nullable=False),
    sa.Column('signal_class', sa.Text(), nullable=False),
    sa.Column('brand_id', sa.UUID(), nullable=True),
    sa.Column('identity_status', sa.Text(), nullable=False),
    sa.Column('identity_basis', postgresql.JSONB(astext_type=sa.Text()), server_default='[]', nullable=False),
    sa.Column('candidate_brand_ids', postgresql.JSONB(astext_type=sa.Text()), server_default='[]', nullable=False),
    sa.Column('subject_name', sa.Text(), nullable=False),
    sa.Column('subject_domain', sa.Text(), nullable=True),
    sa.Column('subject_key', sa.Text(), nullable=False),
    sa.Column('topic_key', sa.Text(), server_default='', nullable=False),
    sa.Column('dedup_key', sa.Text(), nullable=False),
    sa.Column('platform', sa.Text(), nullable=True),
    sa.Column('compensation_type', sa.Text(), server_default='unknown', nullable=False),
    sa.Column('compensation_basis', sa.Text(), nullable=True),
    sa.Column('verification_status', sa.Text(), server_default='unverified', nullable=False),
    sa.Column('evidence_quality', sa.Text(), server_default='weak', nullable=False),
    sa.Column('lifecycle', sa.Text(), server_default='observed', nullable=False),
    sa.Column('first_observed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_observed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('effective_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('freshness_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('freshness_basis', sa.Text(), server_default='observed_only', nullable=False),
    sa.Column('requirements', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('summary', sa.Text(), nullable=True),
    sa.Column('reasons', postgresql.JSONB(astext_type=sa.Text()), server_default='[]', nullable=False),
    sa.Column('policy_version', sa.Text(), nullable=False),
    sa.Column('creator_eligibility', sa.Text(), server_default='not_evaluated', nullable=False),
    sa.Column('eligibility_policy_version', sa.Text(), nullable=True),
    sa.Column('is_synthetic', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("(identity_status = 'resolved') = (brand_id IS NOT NULL)", name='ck_sponsorship_signals_brand_resolved'),
    sa.CheckConstraint("compensation_basis IS NULL OR compensation_basis IN ('explicit_statement', 'disclosure_label', 'creator_reported')", name='ck_sponsorship_signals_comp_basis'),
    sa.CheckConstraint("compensation_type <> 'paid' OR compensation_basis IS NOT NULL", name='ck_sponsorship_signals_paid_basis'),
    sa.CheckConstraint("compensation_type IN ('paid', 'gifted', 'affiliate_commission', 'revenue_share', 'unspecified', 'unknown')", name='ck_sponsorship_signals_compensation'),
    sa.CheckConstraint("creator_eligibility <> 'eligible' OR (eligibility_policy_version IS NOT NULL AND NOT is_synthetic AND signal_class = 'sponsorship_signal' AND identity_status = 'resolved')", name='ck_sponsorship_signals_eligible_guard'),
    sa.CheckConstraint("creator_eligibility IN ('not_evaluated', 'ineligible', 'eligible')", name='ck_sponsorship_signals_eligibility'),
    sa.CheckConstraint("evidence_quality IN ('strong', 'moderate', 'weak')", name='ck_sponsorship_signals_quality'),
    sa.CheckConstraint("freshness_basis IN ('published', 'observed_only')", name='ck_sponsorship_signals_freshness_basis'),
    sa.CheckConstraint("identity_status IN ('resolved', 'ambiguous', 'unresolved')", name='ck_sponsorship_signals_identity'),
    sa.CheckConstraint("lifecycle IN ('observed', 'active', 'expired', 'withdrawn', 'superseded')", name='ck_sponsorship_signals_lifecycle'),
    sa.CheckConstraint("platform IS NULL OR platform IN ('instagram', 'youtube', 'tiktok', 'x', 'facebook', 'linkedin', 'website', 'other')", name='ck_sponsorship_signals_platform'),
    sa.CheckConstraint("signal_class IN ('sponsorship_signal', 'indirect_indicator', 'context_activity', 'brand_discovery_candidate')", name='ck_sponsorship_signals_class'),
    sa.CheckConstraint("signal_type IN ('direct_creator_recruitment', 'disclosed_sponsorship', 'gifted_collaboration', 'affiliate_partnership', 'ambassador_program', 'creator_led_advertising', 'creator_reported_outcome', 'influencer_marketing_hiring', 'agency_recruitment', 'general_advertising_activity', 'product_launch', 'marketing_campaign', 'seasonal_activity', 'brand_discovery')", name='ck_sponsorship_signals_type'),
    sa.CheckConstraint("verification_status <> 'confirmed' OR (identity_status = 'resolved' AND signal_class = 'sponsorship_signal')", name='ck_sponsorship_signals_confirmed'),
    sa.CheckConstraint("verification_status IN ('unverified', 'single_source', 'corroborated', 'confirmed', 'disputed')", name='ck_sponsorship_signals_verification'),
    sa.CheckConstraint('last_observed_at >= first_observed_at', name='ck_sponsorship_signals_seen_order'),
    sa.CheckConstraint('summary IS NULL OR char_length(summary) <= 1000', name='ck_sponsorship_signals_summary'),
    sa.ForeignKeyConstraint(['brand_id'], ['brands.id'], name='fk_sponsorship_signals_brand', ondelete='RESTRICT'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('dedup_key', name='uq_sponsorship_signals_dedup'),
    sa.UniqueConstraint('id', 'is_synthetic', name='uq_sponsorship_signals_id_synthetic')
    )
    op.create_index('ix_sponsorship_signals_brand', 'sponsorship_signals', ['brand_id'], unique=False)
    op.create_index('ix_sponsorship_signals_freshness', 'sponsorship_signals', ['freshness_at'], unique=False)
    op.create_index('ix_sponsorship_signals_subject', 'sponsorship_signals', ['subject_key'], unique=False)
    op.create_index('ix_sponsorship_signals_type_class', 'sponsorship_signals', ['signal_class', 'signal_type'], unique=False)
    op.create_table('evidence_records',
    sa.Column('id', sa.UUID(), nullable=False),
    sa.Column('source_type', sa.Text(), nullable=False),
    sa.Column('source_id', sa.UUID(), nullable=True),
    sa.Column('adapter_key', sa.Text(), nullable=False),
    sa.Column('external_id', sa.Text(), nullable=True),
    sa.Column('identity_key', sa.Text(), nullable=False),
    sa.Column('canonical_url', sa.Text(), nullable=True),
    sa.Column('publisher_key', sa.Text(), nullable=False),
    sa.Column('title', sa.Text(), nullable=True),
    sa.Column('observed_text', sa.Text(), nullable=False),
    sa.Column('language', sa.Text(), nullable=True),
    sa.Column('published_at', sa.DateTime(timezone=True), nullable=True),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('last_observed_at', sa.DateTime(timezone=True), nullable=False),
    sa.Column('observation_count', sa.Integer(), server_default='1', nullable=False),
    sa.Column('revision', sa.Integer(), server_default='1', nullable=False),
    sa.Column('content_fingerprint', sa.Text(), nullable=False),
    sa.Column('near_fingerprint', sa.BigInteger(), nullable=True),
    sa.Column('origin_evidence_id', sa.UUID(), nullable=True),
    sa.Column('provenance', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('verification_status', sa.Text(), server_default='unverified', nullable=False),
    sa.Column('meta', postgresql.JSONB(astext_type=sa.Text()), server_default='{}', nullable=False),
    sa.Column('article_id', sa.UUID(), nullable=True),
    sa.Column('is_synthetic', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("content_fingerprint ~ '^[0-9a-f]{64}$'", name='ck_evidence_records_fingerprint'),
    sa.CheckConstraint("source_type IN ('news_article', 'press_release', 'brand_website', 'creator_recruitment_page', 'social_post', 'video_content', 'ad_library', 'affiliate_page', 'job_posting', 'agency_page', 'ecommerce_listing', 'creator_report', 'manual_research')", name='ck_evidence_records_source_type'),
    sa.CheckConstraint("verification_status IN ('unverified', 'verified', 'disputed', 'rejected')", name='ck_evidence_records_verification'),
    sa.CheckConstraint('canonical_url IS NULL OR char_length(canonical_url) <= 2048', name='ck_evidence_records_url_length'),
    sa.CheckConstraint('char_length(observed_text) <= 20000', name='ck_evidence_records_text_length'),
    sa.CheckConstraint('last_observed_at >= observed_at', name='ck_evidence_records_observed_order'),
    sa.CheckConstraint('observation_count >= 1 AND revision >= 1', name='ck_evidence_records_counters'),
    sa.CheckConstraint('origin_evidence_id IS NULL OR origin_evidence_id <> id', name='ck_evidence_records_origin_self'),
    sa.CheckConstraint('title IS NULL OR char_length(title) <= 500', name='ck_evidence_records_title_length'),
    sa.ForeignKeyConstraint(['article_id'], ['articles.id'], name='fk_evidence_records_article', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['origin_evidence_id'], ['evidence_records.id'], name='fk_evidence_records_origin', ondelete='SET NULL'),
    sa.ForeignKeyConstraint(['source_id'], ['sources.id'], name='fk_evidence_records_source', ondelete='SET NULL'),
    sa.PrimaryKeyConstraint('id'),
    sa.UniqueConstraint('article_id', name='uq_evidence_records_article'),
    sa.UniqueConstraint('id', 'is_synthetic', name='uq_evidence_records_id_synthetic'),
    sa.UniqueConstraint('source_type', 'identity_key', name='uq_evidence_records_identity')
    )
    op.create_index('ix_evidence_records_fingerprint', 'evidence_records', ['content_fingerprint'], unique=False)
    op.create_index('ix_evidence_records_observed_at', 'evidence_records', ['observed_at'], unique=False)
    op.create_index('ix_evidence_records_origin', 'evidence_records', ['origin_evidence_id'], unique=False)
    op.create_index('ix_evidence_records_publisher', 'evidence_records', ['publisher_key'], unique=False)
    op.create_table('relationship_evidence',
    sa.Column('relationship_id', sa.UUID(), nullable=False),
    sa.Column('evidence_id', sa.UUID(), nullable=False),
    sa.Column('is_synthetic', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('observed_at', sa.DateTime(timezone=True), nullable=False),
    sa.ForeignKeyConstraint(['evidence_id', 'is_synthetic'], ['evidence_records.id', 'evidence_records.is_synthetic'], name='fk_relationship_evidence_evidence', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['relationship_id', 'is_synthetic'], ['brand_creator_relationships.id', 'brand_creator_relationships.is_synthetic'], name='fk_relationship_evidence_relationship', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('relationship_id', 'evidence_id', name='pk_relationship_evidence')
    )
    op.create_index('ix_relationship_evidence_evidence', 'relationship_evidence', ['evidence_id'], unique=False)
    op.create_table('signal_evidence',
    sa.Column('signal_id', sa.UUID(), nullable=False),
    sa.Column('evidence_id', sa.UUID(), nullable=False),
    sa.Column('is_synthetic', sa.Boolean(), server_default='false', nullable=False),
    sa.Column('role', sa.Text(), server_default='supporting', nullable=False),
    sa.Column('quote', sa.Text(), nullable=True),
    sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.text('now()'), nullable=False),
    sa.CheckConstraint("role IN ('primary', 'supporting', 'contradicting')", name='ck_signal_evidence_role'),
    sa.CheckConstraint('quote IS NULL OR char_length(quote) <= 600', name='ck_signal_evidence_quote_length'),
    sa.ForeignKeyConstraint(['evidence_id', 'is_synthetic'], ['evidence_records.id', 'evidence_records.is_synthetic'], name='fk_signal_evidence_evidence', ondelete='CASCADE'),
    sa.ForeignKeyConstraint(['signal_id', 'is_synthetic'], ['sponsorship_signals.id', 'sponsorship_signals.is_synthetic'], name='fk_signal_evidence_signal', ondelete='CASCADE'),
    sa.PrimaryKeyConstraint('signal_id', 'evidence_id', name='pk_signal_evidence')
    )
    op.create_index('ix_signal_evidence_evidence', 'signal_evidence', ['evidence_id'], unique=False)


def downgrade() -> None:
    op.drop_index('ix_signal_evidence_evidence', table_name='signal_evidence')
    op.drop_table('signal_evidence')
    op.drop_index('ix_relationship_evidence_evidence', table_name='relationship_evidence')
    op.drop_table('relationship_evidence')
    op.drop_index('ix_evidence_records_publisher', table_name='evidence_records')
    op.drop_index('ix_evidence_records_origin', table_name='evidence_records')
    op.drop_index('ix_evidence_records_observed_at', table_name='evidence_records')
    op.drop_index('ix_evidence_records_fingerprint', table_name='evidence_records')
    op.drop_table('evidence_records')
    op.drop_index('ix_sponsorship_signals_type_class', table_name='sponsorship_signals')
    op.drop_index('ix_sponsorship_signals_subject', table_name='sponsorship_signals')
    op.drop_index('ix_sponsorship_signals_freshness', table_name='sponsorship_signals')
    op.drop_index('ix_sponsorship_signals_brand', table_name='sponsorship_signals')
    op.drop_table('sponsorship_signals')
    op.drop_index('ix_creator_platform_identities_creator', table_name='creator_platform_identities')
    op.drop_table('creator_platform_identities')
    op.drop_index('ix_brand_creator_relationships_creator', table_name='brand_creator_relationships')
    op.drop_table('brand_creator_relationships')
    op.drop_table('observed_creators')
    op.drop_table('adapter_state')
    op.drop_index('ix_adapter_runs_adapter_started', table_name='adapter_runs')
    op.drop_table('adapter_runs')
