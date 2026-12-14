from typing import Any

BASELINE_WEIGHT = 0.75   # past years: local eBird checklists and/or iNaturalist
RECENT_WEIGHT = 0.25     # sightings in the last two weeks
# iNaturalist's share of the score where local checklists are used, out of
# BASELINE_WEIGHT. iNaturalist records lean toward birds people photograph,
# so this nudges striking birds up a little.
INAT_MIN_WEIGHT = 0.10


def _percentile_ranks(scores: dict[str, float]) -> dict[str, float]:
    """Convert raw scores to percentile ranks in [0, 1]. Lowest → 0.0, highest → 1.0."""
    if not scores:
        return {}
    sorted_items = sorted(scores.items(), key=lambda x: x[1])
    n = len(sorted_items)
    if n == 1:
        return {sorted_items[0][0]: 1.0}
    return {s: i / (n - 1) for i, (s, _) in enumerate(sorted_items)}


def compute_expected_scores(
    baseline_scores: dict[str, float],
    recent_scores: dict[str, float],
    local_rates: dict[str, dict] | None = None,
    recency_weight: float = 1.0,
) -> dict[str, dict[str, Any]]:
    """
    Compute expected scores blending local detectability data, iNaturalist
    historical baseline, and eBird recency.

    BASELINE SIGNAL (three tiers by local data density)
      ≥ 50 checklists  → local encounter rate used directly [0, 1].
                          This is the most accurate signal: fraction of
                          effort-filtered eBird checklists that reported the
                          species in this exact cell-week, 2010-2025.
      10–49 checklists → weighted blend of local rate + iNat percentile rank.
                          Weight shifts from iNat (at 10 ck) to local (at 50 ck).
      < 10 / no data   → iNat percentile rank only (observer-bias-corrected,
                          same as original behavior).
      Callers give a thin place rates that also count the area around it,
      marked "borrowed" (local_rates.get_area_rates), so the last two tiers
      are mostly for places outside the lower 48. Borrowed rates score like
      local ones, but don't make a score's confidence High by themselves.

      iNat keeps at least INAT_MIN_WEIGHT (10 of the 75 points) wherever local
      data is used, as a small boost for birds people photograph, unless no
      local checklist reported the bird that week (then it scores 0 for
      past years, so out-of-season birds don't creep back up).

      Where the place has strong local data, birds without it (hybrids,
      birds the dataset can't match or measure) have their iNat rank put on
      the local scale: the bird at iNat's 90th percentile gets the local
      rate of the bird at that percentile among those iNat ranks. Ranks span
      0-1 but encounter rates rarely pass 0.5, so a raw rank would outrank
      every bird the dataset covers.

    RECENCY SIGNAL
      eBird API recent sightings, exponential decay (τ = 14 days). Unaffected
      by baseline source choice.

    RARITY DETECTION
      A species absent from both local rates (rate < 2%) and iNat history but
      present in recent eBird data is flagged as a rarity event. Its recency
      score is dampened so it does not displace common birds in the ranked list
      but is surfaced in the "Rare Sighting Alert" banner.

    EXPECTED SCORE
      expected = (0.75 × baseline_signal + 0.25·w × recency) / (0.75 + 0.25·w)
      All terms in [0, 1]. Local encounter rate is directly interpretable as
      the fraction of birding checklists that recorded the species here.

    RECENCY WEIGHT (w)
      Recent sightings describe the birds around now, so they only help when
      the trip is soon. Callers pass w = 1 for dates within two weeks, fading
      to 0 for dates further away. At w = 0 recent sightings are ignored
      entirely (no recency term, no rarity flags), and the score is the
      baseline signal alone.
    """
    recency_weight = min(max(recency_weight, 0.0), 1.0)
    if recency_weight == 0.0:
        recent_scores = {}

    all_species = set(baseline_scores) | set(recent_scores)
    if local_rates:
        all_species |= set(local_rates)

    b_ranks = _percentile_ranks(baseline_scores)
    # Local rates of the birds iNaturalist ranks here, to put the rank of a
    # bird without local data on the same scale. Only birds both sources know:
    # the local list also holds every rarity reported in the wider area,
    # which would drag the scale down.
    local_scale = sorted(
        local_rates[s]["rate"] for s in baseline_scores
        if s in (local_rates or {}) and local_rates[s]["checklists"] >= 50
    )

    results: dict[str, dict] = {}

    for sci_name in all_species:
        orig_b = baseline_scores.get(sci_name, 0.0)
        orig_r = recent_scores.get(sci_name, 0.0)
        b_rank = b_ranks.get(sci_name, 0.0)

        local = (local_rates or {}).get(sci_name)
        local_rate = local["rate"] if local else 0.0
        local_ck = local["checklists"] if local else 0

        r = orig_r
        rarity_event = False

        # ── Baseline signal ──────────────────────────────────────────────────
        # local_part: how much of the baseline comes from local checklists;
        # the rest comes from iNaturalist (inat_signal).
        inat_signal = b_rank
        on_local_scale = False
        if local and local_ck >= 50:
            local_part = 1.0
            data_source = "local"
        elif local and local_ck >= 10:
            local_part = (local_ck - 10) / 40.0
            data_source = "blended"
        elif local_scale:
            local_part = 0.0
            # Score it like a bird with local data at the same rank: the local
            # rate of the bird ranked there, plus the usual iNat share
            ranked_rate = local_scale[int(b_rank * (len(local_scale) - 1) + 0.5)]
            inat_signal = ((BASELINE_WEIGHT - INAT_MIN_WEIGHT) * ranked_rate
                           + INAT_MIN_WEIGHT * b_rank) / BASELINE_WEIGHT
            on_local_scale = True
            data_source = "inat"
        else:
            local_part = 0.0
            data_source = "inat"
        if local_rate > 0:
            local_part = min(local_part, 1 - INAT_MIN_WEIGHT / BASELINE_WEIGHT)

        # ── Rarity detection ─────────────────────────────────────────────────
        historically_absent = orig_b == 0.0 and local_rate < 0.02
        if historically_absent and orig_r > 0.0:
            rarity_event = True
            r = orig_r * 0.5
        elif local_rate < 0.02 and orig_b > 0.0 and b_rank < 0.20 and orig_r > 0.6:
            rarity_event = True
            r = orig_r * 0.65

        # ── Expected score ───────────────────────────────────────────────────
        # Each part's share of the score; they add up to 1
        w_recent = RECENT_WEIGHT * recency_weight
        baseline_share = BASELINE_WEIGHT / (BASELINE_WEIGHT + w_recent)
        weights = {
            "local": baseline_share * local_part,
            "inat": baseline_share * (1 - local_part),
            "recent": 1 - baseline_share,
        }
        expected = weights["local"] * local_rate + weights["inat"] * inat_signal + weights["recent"] * r

        # ── Confidence ───────────────────────────────────────────────────────
        has_strong_local = local and local_ck >= 50 and not local.get("borrowed")
        has_any_baseline = orig_b > 0 or local_rate > 0
        if has_strong_local or (has_any_baseline and orig_r > 0):
            confidence = "High"
        elif has_any_baseline or orig_r > 0:
            confidence = "Medium"
        else:
            confidence = "Low"

        results[sci_name] = {
            "baseline": orig_b,
            "recent": orig_r,
            "local_rate": local_rate,
            "local_checklists": local_ck,
            "data_source": data_source,
            "inat_rank": b_rank,
            "inat_signal": inat_signal,   # b_rank, or b_rank put on the local scale
            "inat_on_local_scale": on_local_scale,
            "recent_signal": r,           # recent, lowered for rarity events
            "weights": weights,
            "expected": expected,
            "confidence": confidence,
            "rarity_event": rarity_event,
        }

    return results
