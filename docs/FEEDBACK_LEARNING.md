# Using creator feedback later (design notes only: nothing here is implemented)

Phase 13 only **collects** feedback. This note records what the data could support and the traps. No model training, automatic
score adjustment or external analytics exists, and none should be added without a new phase.

## What is stored
Per lead, append-only: relevance (`relevant/not_relevant/unsure`) and outcome (7 values), structured reasons, a private note, a
`creator_reported` source, and a **snapshot of the recommendation at that moment** (final/intent/compatibility/freshness scores,
tier, `scoring_version`, full `score_breakdown` with per-signal contributions, lead status, CRM stage). Re-scoring overwrites the
live lead row; the snapshot is the only faithful record of what the creator judged.

## Possible uses (in order of caution)
1. **Offline evaluation.** Join feedback to snapshots by `scoring_version`; compute e.g. precision@k of "relevant", or
   NDCG with relevance as the label, per scoring version. Compare versions only on leads that were *shown* under each.
2. **Weight tuning.** Fit the three weights (0.40 intent / 0.45 compatibility / 0.15 freshness) or sub-signal contributions
   against relevance labels offline, using the stored breakdown as features; review the result by hand before any change ships
   as a new `scoring_version`.
3. **Learning to rank.** Only after enough labels: pairwise/listwise models over snapshot features. Keep the deterministic
   score as a fallback and as a baseline in every comparison.

## Two targets, do not merge them
- **Relevance** = was the *recommendation* a good fit (about matching).
- **Outcome** = did *outreach* succeed (about the creator's pitch, timing, the brand's budget, luck).
A relevant lead can fail for reasons the recommender cannot influence, and an irrelevant one can succeed. Train relevance
models on relevance, and treat outcomes as a separate, noisier signal (e.g. `positive_response`/`deal_secured` vs
`brand_declined`). `not_pursued` is the creator's choice, not a brand signal. Reason codes help separate causes
(`budget_mismatch`, `outdated_opportunity` are not fit failures; `niche_mismatch` is).

## Known problems
- **Sparse feedback.** Most leads will get none. Use only labelled rows, report counts, and use priors/regularization; avoid
  conclusions per creator.
- **Selection bias.** Feedback exists mostly for leads that were ranked high, shown, opened, notified or saved: the unseen
  (low-ranked or never shown) have no labels. Log what was shown (digests already store snapshots) and use counterfactual /
  inverse-propensity corrections or a small randomized exploration slice before trusting offline gains.
- **Missing outcomes.** Silence is not "no response": many creators never report. Never treat absence as a negative; keep
  `no_response` only when reported. Right-censor: a recent contact has no outcome *yet*.
- **Self-report only.** Outcomes are `creator_reported` and unverified; `platform_verified` is reserved for a future trusted source.
- **Label drift.** Scoring versions and the corpus change; always group by `scoring_version`; old rows without snapshots
  (pre-0012 relevance rows) are unusable for score analysis.
- **Privacy.** Notes are free text and private: exclude them from any pipeline; use reason codes and aggregates. Keep analysis
  inside the platform's database; minimum group sizes (as the agent demand view does with `<k`) before any cross-creator
  aggregate; deletion of a creator cascades to their feedback; no external analytics services.
- **Feedback loops.** Re-ranking by past clicks/feedback can narrow what creators see; keep an exploration share and monitor diversity.
