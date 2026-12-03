"""Matching pipeline: plan -> fan-out -> prefilter -> enrich -> score -> assemble."""
from __future__ import annotations

import asyncio
import html
import logging
import os
import re
from datetime import date, datetime

from ..models import (
    AgencyMapEntry,
    FitTier,
    MatchResponse,
    MatchSummary,
    Opportunity,
    SimilarCompany,
    StartupProfile,
)
from . import eligibility, grants_gov, index, llm, local_llm, sbir, store, usaspending, utah, vocab
from .textmatch import any_stem, has_stem, has_word

log = logging.getLogger(__name__)

SIM_FLOOR = 0.58       # similarity floor: every warehouse program above it is a candidate
ADJACENT_TAIL = 15     # programs just below the floor kept as adjacent context
MAX_CANDIDATES = int(os.environ.get("MAX_CANDIDATES", "400"))  # safety valve on the candidate set
# How many candidates the local model reads per query, best embedding score first.
# A program it did not read can be shown as adjacent context, never as a fit, so a
# cap shortens the list below the first screen in exchange for a faster cold query.
# 0 reads every candidate. scripts/judge_cap.py measures the trade (README has the table).
JUDGE_TOP_K = int(os.environ.get("JUDGE_TOP_K", "120"))
MIN_SHOWN = 5      # below this many real fits, adjacent programs fill in
HISTORY_TOP_N = 15 # award history fetched for the cards shown in full (matches UI TOP_N)

_TIER_ORDER = [FitTier.not_fit, FitTier.adjacent, FitTier.potential, FitTier.likely]

# Score bands per tier: (low, high). Green owns 70-100, yellow 45-69, adjacent 20-44.
_BANDS = {
    FitTier.likely: (70.0, 98.0),
    FitTier.potential: (45.0, 69.0),
    FitTier.adjacent: (20.0, 44.0),
    FitTier.not_fit: (0.0, 19.0),
}


def _select(ranked: list[Opportunity]) -> list[Opportunity]:
    """Show everything that is a real fit - every likely and potential match, no cap.
    Adjacent programs only fill in when there are fewer than MIN_SHOWN real fits, so
    a thin case is never padded to look rich."""
    real = [o for o in ranked if o.fit_tier in (FitTier.likely, FitTier.potential)]
    out = list(real)
    if len(out) < MIN_SHOWN:
        adjacent = [o for o in ranked if o.fit_tier == FitTier.adjacent]
        out = out + adjacent[: MIN_SHOWN - len(out)]
    return out


def _band_score(tier: FitTier, raw: float) -> float:
    """Map a raw 0-100 relevance into its tier's band, preserving order within the tier."""
    lo, hi = _BANDS[tier]
    r = max(0.0, min(100.0, raw)) / 100.0
    return round(lo + r * (hi - lo), 1)



def _reconcile_tier(embedding_tier: FitTier, llm_tier: FitTier) -> FitTier:
    """LLM verdict vs embedding tier. The LLM read the synopsis, so it may demote
    freely (embeddings only saw similarity); it may promote by at most one step
    (a 4B model shouldn't mint a green fit the retrieval never suggested)."""
    emb, judged = _TIER_ORDER.index(embedding_tier), _TIER_ORDER.index(llm_tier)
    if judged <= emb:
        return llm_tier
    return _TIER_ORDER[min(emb + 1, judged)]


def _parse_date(s: str | None):
    if not s:
        return None
    for fmt in ("%m/%d/%Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).date()
        except ValueError:
            continue
    return None


def _grants_hit_to_opp(hit: dict) -> Opportunity:
    return Opportunity(
        source="grants_gov",
        source_id=f"gg-{hit.get('id')}",
        title=html.unescape(hit.get("title") or ""),
        agency=hit.get("agency") or hit.get("agencyCode") or "",
        agency_code=hit.get("agencyCode") or "",
        program=hit.get("number") or "",
        cfda=hit.get("cfdaList") or [],
        status=hit.get("oppStatus") or "",
        open_date=hit.get("openDate"),
        close_date=hit.get("closeDate"),
        url=grants_gov.link_for(hit.get("id")),
        summary="",
    )


async def run_match(profile: StartupProfile) -> MatchResponse:
    plan = await llm.plan_queries(profile)
    log.info("query plan: %s", plan.model_dump())
    rd = _has_rd_signal(profile)
    # The fallback keywords describe every company, so award history found with them
    # is not "technology similar to yours": skip the SBIR lookups instead of building
    # pathway cards and a "companies like you" list on it.
    specific = not vocab.is_generic(plan.keywords)
    topics = (plan.research_topics or plan.keywords[:4]) if specific else []

    hits, sbir_opps, similar_rows = await asyncio.gather(
        grants_gov.search_many(plan.keywords[:8], rows_each=30),   # freshness: anything posted since last harvest
        asyncio.to_thread(sbir.pathway_opportunities, topics, profile.state),
        asyncio.to_thread(sbir.similar_awards, topics, profile.state, 400),
    )
    kw_by_id = {f"gg-{h.get('id')}": h.get("_matched_keywords", []) for h in hits}

    # Stage A: score the ENTIRE warehouse (all posted + forecasted programs) against the
    # profile via the in-memory embedding index; live title hits not yet in the warehouse
    # are added so brand-new postings still surface. No count cap: every program above
    # the similarity floor is a candidate, plus a short adjacent tail below it.
    query = " ".join(filter(None, [profile.description, profile.industry, " ".join(profile.technology or [])]))
    scored = await asyncio.to_thread(index.score_all, query)
    known = {d["source_id"] for d, _ in scored}
    opps: list[Opportunity] = []
    for d, sim in scored:
        if sim >= SIM_FLOOR or len(opps) < ADJACENT_TAIL:
            o = Opportunity(**{k: v for k, v in d.items() if k in Opportunity.model_fields})
            o.fit_tier = FitTier.adjacent
            opps.append(o)
        elif len(opps) >= ADJACENT_TAIL and sim < SIM_FLOOR:
            break
    for h in hits:
        if f"gg-{h.get('id')}" not in known:
            opps.append(_grants_hit_to_opp(h))
    if len(opps) > MAX_CANDIDATES:
        log.warning("candidate set %d exceeds MAX_CANDIDATES=%d; truncating (raise env to lift)", len(opps), MAX_CANDIDATES)
        opps = opps[:MAX_CANDIDATES]
    log.info("candidates: %d (floor %.2f) from %d warehouse programs + %d live hits", len(opps), SIM_FLOOR, len(scored), len(hits))

    # Stage B: full details for the survivors - synopsis, award data, applicant types
    await _attach_details(opps)
    # warehouse: persist everything we fetched, queryable by any other process
    await asyncio.to_thread(store.upsert_opportunities, opps)

    # Stage C: score with real program text
    candidates = [
        {
            "source_id": o.source_id,
            "title": o.title,
            "agency": o.agency,
            "summary": o.summary[:500],
            "keywords_matched": kw_by_id.get(o.source_id, []),
        }
        for o in opps
    ]
    scores, overall_note = await llm.score_opportunities(profile, candidates)
    for o in opps:
        if o.source_id in scores:
            o.score, o.fit_tier, _ = scores[o.source_id]

    # Stage C2: local LLM (MLX, offline) reads each synopsis and judges real relevance.
    # Blend: 55% LLM verdict, 45% embedding score. Tier: the LLM can demote by one
    # notch, veto outright with not_a_fit, and promote by at most one; the parsed
    # applicant-type code (authoritative) overrides its "can't apply" guess.
    opps.sort(key=lambda o: o.score, reverse=True)
    # The model reads the best-scoring candidates, up to JUDGE_TOP_K. A company with no
    # R&D signal can't have real federal fits (gate below), so reading more than a short
    # top slice would only delay the honest answer.
    judged_set = _judged_slice(opps, rd)
    verdicts = await local_llm.judge(
        profile,
        [
            {
                "source_id": o.source_id, "title": o.title, "agency": o.agency,
                "summary": o.summary, "eligible_applicants": o.eligible_applicants,
                "eligibility_flag": o.eligibility_flag,
            }
            for o in judged_set
        ],
    )
    judged_ids = {sid for sid in verdicts}
    # A program the LLM never read is unvetted: it can appear as adjacent context but
    # never as a real (likely/potential) fit, so unread programs can't out-rank read ones.
    if verdicts:
        for o in opps:
            if o.source_id not in judged_ids and o.fit_tier in (FitTier.likely, FitTier.potential):
                o.fit_tier = FitTier.adjacent
    for o in judged_set:
        v = verdicts.get(o.source_id)
        if not v:
            continue
        # verdicts arrive validated (local_llm.normalize): relevance is a number in
        # 0-100 and fit_tier one of the four tier values
        o.llm_reason = v["reason"]
        o.score = round(0.55 * v["relevance"] + 0.45 * o.score, 1)
        o.fit_tier = _reconcile_tier(o.fit_tier, FitTier(v["fit_tier"]))
        # "can't apply" from the model only counts when the official applicant list agrees
        if (
            not v["startup_can_apply"]
            and o.eligibility_flag != "ok"
            and o.fit_tier == FitTier.likely
        ):
            o.fit_tier = FitTier.potential

    # Stage D: eligibility gate - a program that can't fund a for-profit startup is
    # adjacent intelligence, not a recommendation
    profile_text = _profile_text(profile)
    for o in opps:
        if o.eligibility_flag == "likely_ineligible" and o.fit_tier in (FitTier.likely, FitTier.potential):
            o.fit_tier = FitTier.adjacent
            o.score = min(o.score, 52.0)
        elif _is_foreign_affairs(o) and o.fit_tier in (FitTier.likely, FitTier.potential):
            # embassy/public-diplomacy grants fund programming abroad, not US startup R&D,
            # however topical their titles sound
            o.fit_tier = FitTier.adjacent
            o.score = min(o.score, 50.0)
        elif _sector_mismatch(o, profile_text) and o.fit_tier == FitTier.likely:
            # related technology but a different customer sector: one notch down
            o.fit_tier = FitTier.potential
            o.score -= 15.0

    # SBIR pathway cards: deterministic score from award history depth
    for o in sbir_opps:
        n = o.history.similar_companies if o.history else 0
        o.score, o.fit_tier, o.eligibility_flag = _sbir_card_fit(n, rd)

    opps = [o for o in opps if o.fit_tier != FitTier.not_fit]
    tier_rank = {FitTier.likely: 3, FitTier.potential: 2, FitTier.adjacent: 1, FitTier.not_fit: 0}
    # One scale, not two: the tier decides the band, similarity decides the position
    # inside it, so a shown score can never contradict the tier next to it.
    for o in sbir_opps + opps:
        o.score = _band_score(o.fit_tier, o.score)
    ranked = sorted(
        sbir_opps + opps, key=lambda o: (tier_rank[o.fit_tier], o.score), reverse=True
    )
    merged = _select(ranked)

    # An SBIR pathway with deep award history belongs on the map even when posted
    # grants edge it out on score - it's the canonical non-dilutive route.
    best_sbir = max(sbir_opps, key=lambda o: o.score, default=None)
    if (
        best_sbir
        and best_sbir not in merged
        and rd
        and best_sbir.history
        and best_sbir.history.similar_companies >= 8
    ):
        merged.append(best_sbir)
        merged.sort(key=lambda o: (tier_rank[o.fit_tier], o.score), reverse=True)

    if not rd:
        # No R&D signal (e.g. a consumer marketplace): federal grants fund research, services
        # by eligible institutions, or SBIR R&D - none of which this company does. Nothing
        # can be a real fit; keep the map honest and show programs only as adjacent context.
        for o in merged:
            if o.fit_tier in (FitTier.likely, FitTier.potential):
                o.fit_tier = FitTier.adjacent
                o.score = _band_score(FitTier.adjacent, o.score)
        merged.sort(key=lambda o: (tier_rank[o.fit_tier], o.score), reverse=True)
        merged = merged[:MIN_SHOWN]  # a handful of adjacent programs, not a wall of them

    # Weak overall = no R&D signal, or fewer than 3 real fits, or nothing green at all.
    # Keyed on tiers (judgment), not banded scores (position within a tier).
    n_fits = len([o for o in merged if o.fit_tier in (FitTier.likely, FitTier.potential)])
    n_green = len([o for o in merged if o.fit_tier == FitTier.likely])
    weak_overall = (not rd) or n_fits <= 2 or n_green == 0
    if not overall_note and weak_overall:
        overall_note = (
            "Traditional federal grants look like a weak fit for this business model - most "
            "programs below are adjacent at best. Consider state/local economic development "
            "programs, SBA lending (7(a)/microloans), and government customers rather than "
            "grant funding as the primary path."
        )

    if profile.state == "UT":
        merged.extend(utah.match_programs(profile.description, profile.industry, max_n=3))

    # Stage E: history for the top federal cards + explanations for everything
    # History (USAspending) only for the cards shown in full - the collapsed tail
    # doesn't display it, and each lookup is a network/DB round trip.
    await _attach_history(merged[:HISTORY_TOP_N], profile)
    expl = await asyncio.gather(
        *(
            llm.explain(
                profile,
                {
                    "title": o.title, "agency": o.agency, "program": o.program,
                    "summary": o.summary[:600], "close_date": o.close_date,
                    "award_range": [o.award_floor_usd, o.award_ceiling_usd],
                    "cost_sharing": o.cost_sharing,
                    "eligibility_flag": o.eligibility_flag,
                    "eligible_applicants": o.eligible_applicants,
                    "llm_reason": o.llm_reason,
                },
            )
            for o in merged
        ),
        return_exceptions=True,
    )
    for o, e in zip(merged, expl):
        if not isinstance(e, Exception):
            o.explanation = e

    result = MatchResponse(
        summary=_summarize(merged, overall_note),
        opportunities=merged,
        similar_companies=_similar_companies(similar_rows, profile.state),
        agency_map=_agency_map(merged, similar_rows),
    )
    await asyncio.to_thread(store.save_match_run, profile, result)
    return result


# ------------------------------------------------------------------ stages

DETAIL_FIELDS = (
    "award_floor_usd", "award_ceiling_usd", "estimated_total_funding_usd", "expected_awards",
    "cost_sharing", "summary", "close_date", "eligibility_flag", "eligible_applicants",
)
# The stored synopsis and applicant list are part of the key a model verdict is cached
# under, so the nightly harvest and a live refresh have to cut them the same way.
SUMMARY_MAX = 1500
APPLICANTS_MAX = 8


def enrich(o: Opportunity, data: dict) -> None:
    """Fill an opportunity's detail fields from a Grants.gov fetchOpportunity record."""
    syn = data.get("synopsis") or {}
    o.award_floor_usd = _num(syn.get("awardFloor"))
    o.award_ceiling_usd = _num(syn.get("awardCeiling"))
    o.estimated_total_funding_usd = _num(syn.get("estimatedFunding"))
    o.expected_awards = int(_num(syn.get("numberOfAwards")) or 0) or None
    o.cost_sharing = syn.get("costSharing") in (True, "true", "Yes", "yes")
    # a record that comes back without a synopsis does not erase the one already held
    o.summary = _strip_html(syn.get("synopsisDesc") or "")[:SUMMARY_MAX] or o.summary
    # fetchOpportunity format: "2026-08-20-00-00-00" -> "08/20/2026"
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", syn.get("responseDateStr") or "")
    if m:
        o.close_date = f"{m.group(2)}/{m.group(3)}/{m.group(1)}"
    flag, descs = eligibility.evaluate(syn.get("applicantTypes") or [], o.summary)
    o.eligibility_flag = flag
    o.eligible_applicants = descs[:APPLICANTS_MAX]


async def _attach_details(opps: list[Opportunity]) -> None:
    """Warehouse first, network only for gaps. The harvester has already enriched the
    opportunities in MongoDB; a live match reuses those documents (fresh within
    FRESH_HOURS) and calls fetchOpportunity only for the ones that are older or that
    the harvester has not seen yet."""
    gg = [o for o in opps if o.source == "grants_gov"]
    cached = await asyncio.to_thread(
        store.cached_details, [o.source_id for o in gg], store.FRESH_HOURS
    )
    missing: list[Opportunity] = []
    for o in gg:
        doc = cached.get(o.source_id)
        if doc:
            for f in DETAIL_FIELDS:
                if doc.get(f) not in (None, "", []):
                    setattr(o, f, doc[f])
        else:
            missing.append(o)
    log.info("details: %d from warehouse, %d fetched live", len(gg) - len(missing), len(missing))
    if not missing:
        return

    details = await grants_gov.fetch_details_many([o.source_id.removeprefix("gg-") for o in missing])
    for o in missing:
        d = details.get(o.source_id.removeprefix("gg-"))
        if d:
            enrich(o, d)


async def _attach_history(opps: list[Opportunity], profile: StartupProfile) -> None:
    async def one(o: Opportunity) -> None:
        if o.source == "grants_gov" and o.cfda:
            o.history = await asyncio.to_thread(
                store.cached_history, o.cfda, profile.state, store.FRESH_HOURS
            )
            if o.history:
                return
            o.history = await usaspending.awards_for_cfda(o.cfda, profile.state)
            if o.history:
                await asyncio.to_thread(store.save_history, o.cfda, profile.state, o.history)

    await asyncio.gather(*(one(o) for o in opps))


# ------------------------------------------------------------------ intelligence

def _similar_companies(rows, state) -> list[SimilarCompany]:
    by_co: dict[str, dict] = {}
    for r in rows:
        c = by_co.setdefault(
            r["company"],
            {"state": r["state"], "agency": {}, "total": 0.0, "n": 0, "year": 0, "title": r["title"], "program": f"{r['program']}"},
        )
        c["total"] += r["award_amount"] or 0
        c["n"] += 1
        c["year"] = max(c["year"], r["award_year"] or 0)
        c["agency"][r["agency"]] = c["agency"].get(r["agency"], 0) + 1
    ranked = sorted(
        by_co.items(),
        key=lambda kv: (kv[1]["state"] == state, kv[1]["total"]),
        reverse=True,
    )
    out = []
    for name, c in ranked[:8]:
        top_agency = max(c["agency"], key=c["agency"].get) if c["agency"] else ""
        out.append(
            SimilarCompany(
                name=(name or "").title(),
                state=c["state"] or "",
                agency=sbir._short_agency(top_agency),
                program=c["program"],
                total_usd=c["total"],
                awards=c["n"],
                latest_year=c["year"] or None,
                example_title=c["title"][:90],
            )
        )
    return out


# Grants.gov and SBIR.gov name the same agencies differently; fold them so the
# agency map shows one row per real agency (NIH rolls up under HHS, etc.).
_AGENCY_CANON = [
    (("national institutes of health", "hhs", "health and human services", "food and drug", "cdc", "ahrq", "hrsa", "national coordinator", "onc", "samhsa", "cms"), "HHS", "Health and Human Services (incl. NIH, FDA, CDC)"),
    (("national science foundation", "nsf"), "NSF", "National Science Foundation"),
    (("department of defense", "department of war", "dod", "dow", "army", "navy", "air force", "darpa", "defense"), "DOD", "Department of Defense"),
    (("department of energy", "doe", "office of science", "national energy technology", "arpa-e"), "DOE", "Department of Energy"),
    (("environmental protection", "epa"), "EPA", "Environmental Protection Agency"),
    (("homeland security", "dhs", "cisa"), "DHS", "Department of Homeland Security"),
    (("aeronautics and space", "nasa"), "NASA", "NASA"),
    (("agriculture", "usda", "nifa"), "USDA", "Department of Agriculture"),
    (("department of commerce", "nist", "noaa", "economic development administration", "eda"), "DOC", "Department of Commerce (incl. NIST, EDA)"),
    (("bureau of reclamation", "department of the interior", "interior", "usbr"), "DOI", "Department of the Interior"),
    (("department of education", "ed"), "ED", "Department of Education"),
    (("department of labor", "dol"), "DOL", "Department of Labor"),
    (("department of transportation", "dot", "fhwa", "faa"), "DOT", "Department of Transportation"),
    (("small business administration", "sba"), "SBA", "Small Business Administration"),
    (("department of state",), "DOS", "Department of State"),
    (("department of justice", "doj"), "DOJ", "Department of Justice"),
    (("housing and urban development", "hud"), "HUD", "Department of Housing and Urban Development"),
]
_AGENCY_FULL = {short: full for _, short, full in _AGENCY_CANON}
# A Grants.gov agency code starts with its department ("HHS-NIH11", "DOD-ONR"), under
# these spellings for two of them. USDOT is the Treasury there, so it is not listed.
_CODE_ALIASES = {"USDOJ": "DOJ", "PAMS": "DOE"}


def _canon_agency(name: str, code: str = "") -> tuple[str, str]:
    """(short, full) name of the department an opportunity or award belongs to.

    The agency code decides when there is one, since it names the department outright;
    SBIR awards carry only a name, which is matched against the table. Needles are
    whole words: as substrings, "epa" sits inside "department" and "nist" inside
    "administration"."""
    prefix = (code or "").split("-")[0].strip().upper()
    prefix = _CODE_ALIASES.get(prefix, prefix)
    if prefix in _AGENCY_FULL:
        return prefix, _AGENCY_FULL[prefix]
    name = name or ""
    for needles, short, full in _AGENCY_CANON:
        if any(has_word(name, n) for n in needles):
            return short, full
    return sbir._short_agency(name), name


def _agency_map(opps: list[Opportunity], sbir_rows) -> list[AgencyMapEntry]:
    entries: dict[str, AgencyMapEntry] = {}
    for o in opps:
        if o.source not in ("grants_gov", "sbir") or not o.agency:
            continue
        short, full = _canon_agency(o.agency, o.agency_code)
        e = entries.setdefault(short, AgencyMapEntry(agency=full, short=short))
        e.open_opportunities += 1
        if not e.note and o.fit_tier == FitTier.likely:
            e.note = f"e.g. {o.title[:70]}"
    for r in sbir_rows:
        short, full = _canon_agency(r.get("agency") or "")
        e = entries.setdefault(short, AgencyMapEntry(agency=full, short=short))
        e.similar_awards_since_2018 += 1
    ranked = sorted(
        entries.values(),
        key=lambda e: (e.open_opportunities, e.similar_awards_since_2018),
        reverse=True,
    )
    return [e for e in ranked if e.open_opportunities or e.similar_awards_since_2018 >= 3][:6]


# ------------------------------------------------------------------ shared helpers

FOREIGN_AFFAIRS_MARKERS = (
    "embassy", "consulate", "u.s. mission", "public diplomacy", "american spaces",
    "department of state", "agency for international development",
)


def _is_foreign_affairs(o: Opportunity) -> bool:
    blob = f"{o.agency} {o.title} {o.summary[:300]}"
    return (
        any_stem(blob, FOREIGN_AFFAIRS_MARKERS)
        or o.agency_code.upper().startswith(("DOS", "USAID"))
    )


OIL_GAS_MARKERS = ("oil and gas", "petroleum", "fossil energy", "oilfield", "produced water")


def _sector_mismatch(o: Opportunity, profile_text: str) -> bool:
    """Candidate is an oil & gas program but the company never mentions that sector."""
    cand = f"{o.title} {o.summary[:300]}"
    return any_stem(cand, OIL_GAS_MARKERS) and not any_stem(
        profile_text, OIL_GAS_MARKERS + ("oil", "gas", "energy")
    )


RD_TERMS = (
    "r&d", "research", "develop", "ai", "machine learning", "sensor", "hardware",
    "clinical", "biotech", "manufactur", "cyber", "engineering", "prototype",
    "patent", "deep tech", "platform",
)
CONSUMER_TERMS = ("marketplace", "parents", "consumer", "enrichment", "booking", "e-commerce")


def _profile_text(profile: StartupProfile) -> str:
    return " ".join(
        filter(None, [profile.description, profile.industry, " ".join(profile.technology or [])])
    ).lower()


def _has_rd_signal(profile: StartupProfile) -> bool:
    """SBIR/most federal grants fund R&D. Consumer businesses without R&D language
    should be told the truth instead of shown inflated matches.

    This is a keyword test, not a judgment: a company that describes real R&D in
    other words reads as having none, and one that uses these words loosely passes."""
    text = _profile_text(profile)
    consumer = any_stem(text, CONSUMER_TERMS)
    rd_hits = sum(1 for w in RD_TERMS if has_stem(text, w))
    if consumer:
        return rd_hits >= 3  # a consumer marketplace needs real R&D language to count
    return rd_hits >= 1


def _judged_slice(opps: list[Opportunity], rd: bool) -> list[Opportunity]:
    """The candidates (already sorted best first) that the local model reads."""
    if not rd:
        return opps[:ADJACENT_TAIL]
    return list(opps) if JUDGE_TOP_K <= 0 else opps[:JUDGE_TOP_K]


def _sbir_card_fit(similar_companies: int, rd: bool) -> tuple[float, FitTier, str]:
    """(score, tier, eligibility flag) of an SBIR pathway card.

    The card is a recurring program, not a posted opportunity, so no model reads it:
    its fit comes from how many companies won SBIR awards on the same topics. SBIR
    funds R&D, so without an R&D signal the card is adjacent context at most."""
    n = similar_companies
    score = min(92.0, 68.0 + n / 8)
    if not rd:
        return min(score, 48.0), FitTier.adjacent, "verify"
    tier = FitTier.likely if n >= 40 else FitTier.potential if n >= 8 else FitTier.adjacent
    return score, tier, "ok"


def _num(v):
    try:
        f = float(str(v).replace(",", ""))
        return f if f > 0 else None
    except (TypeError, ValueError):
        return None


def _strip_html(s: str) -> str:
    return html.unescape(re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", s)).strip())


def _summarize(opps: list[Opportunity], overall_note: str) -> MatchSummary:
    today = date.today()
    closing_soon = 0
    for o in opps:
        d = _parse_date(o.close_date)
        if d and 0 <= (d - today).days <= 90:
            closing_soon += 1
    total_value = sum(o.award_ceiling_usd or 0 for o in opps)
    return MatchSummary(
        high_potential=sum(1 for o in opps if o.fit_tier == FitTier.likely),
        total_potential_value_usd=total_value,
        agencies=len({_canon_agency(o.agency, o.agency_code)[0] for o in opps if o.agency and o.source != "utah"}),
        closing_within_90_days=closing_soon,
        overall_note=overall_note,
    )
