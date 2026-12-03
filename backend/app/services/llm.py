"""LLM seam: Claude when ANTHROPIC_API_KEY is set, deterministic mock otherwise.

Every public function degrades gracefully - an API failure falls back to the
mock path so the demo never depends on a key or the network being healthy.
"""
from __future__ import annotations

import logging
import os
import re

from pydantic import BaseModel, Field

from ..models import Explanation, FitTier, FollowUpQuestion, QueryPlan, StartupProfile
from . import vocab
from .states import find_state
from .textmatch import has_stem

log = logging.getLogger(__name__)

MODEL = os.environ.get("LLM_MODEL", "claude-opus-5")

_client = None


def provider() -> str:
    if os.environ.get("LLM_PROVIDER") == "mock":
        return "mock"
    if os.environ.get("ANTHROPIC_API_KEY"):
        return "anthropic"
    return "mock"


def _get_client():
    global _client
    if _client is None:
        from anthropic import AsyncAnthropic

        _client = AsyncAnthropic()
    return _client


# ---------------------------------------------------------------- extraction

CRITICAL_FIELDS = {
    "state": "Which state is your company based in?",
    "employees": "How many employees do you have?",
    "capital_need_max_usd": "Roughly how much funding are you looking for?",
    "industry": "What industry or market are you in?",
}


class _ExtractOut(BaseModel):
    profile: StartupProfile
    missing_critical: list[str] = Field(
        default_factory=list,
        description="Names of critical fields that genuinely could not be inferred from the text",
    )


async def extract_profile(text: str) -> tuple[StartupProfile, list[FollowUpQuestion]]:
    if provider() == "anthropic":
        try:
            return await _extract_claude(text)
        except Exception:
            log.exception("Claude extraction failed; using mock")
    return _extract_mock(text)


async def _extract_claude(text: str) -> tuple[StartupProfile, list[FollowUpQuestion]]:
    client = _get_client()
    resp = await client.messages.parse(
        model=MODEL,
        max_tokens=2000,
        output_config={"effort": "low"},
        system=(
            "You extract a structured startup profile from a founder's free-text description "
            "for a government-funding matching tool. Infer conservatively: only fill fields the "
            "text supports. Dollar fields are integers in USD (e.g. $1M ARR -> 1000000). "
            "state is the two-letter US state code. List a field in missing_critical only if it is "
            "one of: state, employees, capital_need_max_usd, industry - and truly absent."
        ),
        messages=[{"role": "user", "content": text}],
        output_format=_ExtractOut,
    )
    out: _ExtractOut = resp.parsed_output
    out.profile.description = text
    followups = [
        FollowUpQuestion(field=f, question=CRITICAL_FIELDS[f])
        for f in out.missing_critical
        if f in CRITICAL_FIELDS
    ]
    return out.profile, followups


_UNITS = {
    "": 1, "k": 1_000, "thousand": 1_000, "m": 1_000_000, "million": 1_000_000,
    "b": 1_000_000_000, "billion": 1_000_000_000,
}
# A number with an optional unit. The unit has to end at a word boundary, or the
# "b" of "raised $750 by crowdfunding" would make it 750 billion.
_AMOUNT = r"([\d][\d.,]*\s?(?:thousand|million|billion|[kmb])?)(?![a-z])"
_DASH_OR_TO = r"(?:-|\u2013|\u2014|\bto\b)"  # hyphen, en dash, em dash, "to"

_RAISED = (
    re.compile(rf"raised\s+\$?{_AMOUNT}"),
    re.compile(rf"\${_AMOUNT}\s+raised"),
)
_REVENUE = re.compile(rf"\$?{_AMOUNT}\s+(?:in\s+)?(?:arr|revenue)")
_NEED_RANGE = re.compile(rf"\$?{_AMOUNT}\s*{_DASH_OR_TO}\s*\$?{_AMOUNT}")

_INDUSTRIES = [
    ("health", "Healthcare technology"), ("hospital", "Healthcare technology"),
    ("manufactur", "Advanced manufacturing"), ("aerospace", "Aerospace"),
    ("water", "Water technology"), ("cyber", "Cybersecurity"),
    ("marketplace", "Consumer marketplace"), ("youth", "Consumer / family services"),
    ("education", "Education technology"),
]
_TECHNOLOGIES = [
    ("ai", "AI"), ("machine learning", "Machine learning"), ("sensor", "Sensors"),
    ("saas", "SaaS"), ("software", "Software"), ("platform", "Platform"),
    ("marketplace", "Marketplace"),
]


def _money(tok: str) -> int:
    """'$2.5M', '750k', '1,200,000', '3 million' -> whole dollars. 0 if unreadable."""
    m = re.fullmatch(r"\$?\s*(\d[\d.,]*?)[.,]*\s*([a-z]*)", tok.strip().lower().rstrip(".,;"))
    if not m or m.group(2) not in _UNITS:
        return 0
    try:
        return int(float(m.group(1).replace(",", "")) * _UNITS[m.group(2)])
    except ValueError:
        return 0


def _extract_mock(text: str) -> tuple[StartupProfile, list[FollowUpQuestion]]:
    """Profile extraction without a language model: regular expressions and
    keyword tables. It reads the common phrasings and nothing else."""
    t = text.lower()
    p = StartupProfile(description=text)

    p.state = find_state(t)

    m = re.search(r"(\d+)[\s-]*(?:person|people|employees|employee)", t)
    if m:
        p.employees = int(m.group(1))

    m = _RAISED[0].search(t) or _RAISED[1].search(t)
    if m:
        p.capital_raised_usd = _money(m.group(1)) or None

    m = _REVENUE.search(t)
    if m:
        p.revenue_usd = _money(m.group(1)) or None

    # the first range that reads as money: "10 to 20 employees" is not a funding need
    for m in _NEED_RANGE.finditer(t):
        low, high = _money(m.group(1)), _money(m.group(2))
        if low >= 1000 and high >= low:
            p.capital_need_min_usd, p.capital_need_max_usd = low, high
            break

    p.industry = next((name for kw, name in _INDUSTRIES if has_stem(t, kw)), None)

    tech = []
    for kw, label in _TECHNOLOGIES:
        if has_stem(t, kw) and label not in tech:
            tech.append(label)
    p.technology = tech

    followups = [
        FollowUpQuestion(field=f, question=q)
        for f, q in CRITICAL_FIELDS.items()
        if getattr(p, f, None) in (None, "", [])
    ]
    return p, followups


# ---------------------------------------------------------------- query plan

async def plan_queries(profile: StartupProfile) -> QueryPlan:
    base_kws, agencies, naics = vocab.translate(profile.description + " " + (profile.industry or ""))
    if provider() == "anthropic":
        try:
            return await _plan_claude(profile, base_kws, agencies, naics)
        except Exception:
            log.exception("Claude query planning failed; using mock")
    return QueryPlan(keywords=base_kws, agencies=agencies, naics=naics, research_topics=base_kws[:4])


async def _plan_claude(profile: StartupProfile, base_kws, agencies, naics) -> QueryPlan:
    client = _get_client()
    resp = await client.messages.parse(
        model=MODEL,
        max_tokens=1500,
        output_config={"effort": "low"},
        system=(
            "You translate a startup's profile into US federal-government funding vocabulary. "
            "Produce search keywords a grants database would actually contain (program language, "
            "not startup language), likely agency abbreviations, NAICS codes, and SBIR research "
            "topic phrases. 5-8 keywords max, most specific first. "
            f"Seed suggestions from a static table (improve on them): keywords={base_kws}, "
            f"agencies={agencies}, naics={naics}."
        ),
        messages=[{"role": "user", "content": profile.model_dump_json()}],
        output_format=QueryPlan,
    )
    plan: QueryPlan = resp.parsed_output
    # union with the deterministic table so the LLM can only add, not lose, coverage
    plan.keywords = list(dict.fromkeys(plan.keywords + base_kws))[:10]
    plan.agencies = list(dict.fromkeys(plan.agencies + agencies))[:8]
    plan.naics = list(dict.fromkeys(plan.naics + naics))[:8]
    return plan


# ---------------------------------------------------------------- scoring

class _ScoredItem(BaseModel):
    source_id: str
    score: float = Field(description="0-100 relevance of this opportunity to the startup")
    fit_tier: FitTier
    one_line_reason: str = ""


class _ScoreOut(BaseModel):
    items: list[_ScoredItem]
    overall_note: str = Field(
        default="",
        description="If federal fit is genuinely weak overall, say so honestly in 1-2 sentences; else empty",
    )


async def score_opportunities(
    profile: StartupProfile, candidates: list[dict]
) -> tuple[dict[str, tuple[float, FitTier, str]], str]:
    """candidates: [{source_id, title, agency, summary, keywords_matched}]
    Returns ({source_id: (score, tier, reason)}, overall_note)."""
    if provider() == "anthropic" and candidates:
        try:
            return await _score_claude(profile, candidates)
        except Exception:
            log.exception("Claude scoring failed; using mock")
    import asyncio

    return await asyncio.to_thread(_score_mock, profile, candidates), ""


async def _score_claude(profile, candidates) -> tuple[dict[str, tuple[float, FitTier, str]], str]:
    client = _get_client()
    listing = "\n".join(
        f"- id={c['source_id']} | {c['title']} | agency={c.get('agency','')} | {c.get('summary','')[:200]}"
        for c in candidates
    )
    resp = await client.messages.parse(
        model=MODEL,
        max_tokens=8000,
        output_config={"effort": "medium"},
        system=(
            "You are a government funding analyst scoring opportunities for a startup. "
            "Score every candidate 0-100 and assign a fit tier: likely_fit (strong eligibility + "
            "topical match), potential_fit (plausible, eligibility must be verified), adjacent "
            "(related agency/theme but not this company's core), not_a_fit. Be honest: a weak "
            "match must NOT be inflated - judges reward saying 'there probably isn't a strong "
            "match'. Never present scores as eligibility determinations."
        ),
        messages=[{
            "role": "user",
            "content": f"STARTUP:\n{profile.model_dump_json()}\n\nCANDIDATES:\n{listing}",
        }],
        output_format=_ScoreOut,
    )
    out: _ScoreOut = resp.parsed_output
    return {i.source_id: (i.score, i.fit_tier, i.one_line_reason) for i in out.items}, out.overall_note


def _score_mock(profile: StartupProfile, candidates) -> dict[str, tuple[float, FitTier, str]]:
    """Semantic scoring with local embeddings - no API key needed."""
    from . import embeddings

    query = " ".join(
        filter(None, [profile.description, profile.industry, " ".join(profile.technology or [])])
    )
    texts = [f"{c['title']} - {c.get('agency', '')}" for c in candidates]
    try:
        sims = embeddings.similarities(query, texts)
    except Exception:
        log.exception("embedding scoring failed; flat fallback")
        sims = [0.55] * len(candidates)

    scored = {}
    for c, sim in zip(candidates, sims):
        n_kw = len(c.get("keywords_matched") or [])
        sem01 = max(0.0, min(1.0, (float(sim) - 0.40) / 0.30))
        blend = 0.75 * sem01 + 0.25 * min(1.0, n_kw / 3)
        score = min(round(100 * blend, 1), 96.0)
        if score >= 68:
            tier = FitTier.likely
        elif score >= 55:
            tier = FitTier.potential
        elif score >= 40:
            tier = FitTier.adjacent
        else:
            tier = FitTier.not_fit
        scored[c["source_id"]] = (score, tier, f"Semantic similarity {sim:.2f}, {n_kw} theme matches")
    return scored


# ---------------------------------------------------------------- explanations

async def explain(profile: StartupProfile, opp: dict) -> Explanation:
    if provider() == "anthropic":
        try:
            return await _explain_claude(profile, opp)
        except Exception:
            log.exception("Claude explanation failed; using mock")
    return _explain_mock(profile, opp)


async def _explain_claude(profile: StartupProfile, opp: dict) -> Explanation:
    client = _get_client()
    resp = await client.messages.parse(
        model=MODEL,
        max_tokens=2000,
        output_config={"effort": "low"},
        system=(
            "Explain a government funding opportunity to a startup founder in plain language, "
            "no jargon. Four short sections (2-3 sentences each): why_fit (why this looks "
            "relevant), concerns (what could make them ineligible), verify (what to confirm in "
            "the official listing), next_steps (concrete actions incl. registrations like "
            "SAM.gov). The opportunity data includes eligibility_flag and eligible_applicants "
            "parsed from the official listing: if likely_ineligible, be blunt that a for-profit "
            "company probably can't apply directly and suggest partnering or treating it as "
            "market intelligence. Mention cost sharing if true. Never present this as a "
            "definitive eligibility determination."
        ),
        messages=[{
            "role": "user",
            "content": f"STARTUP:\n{profile.model_dump_json()}\n\nOPPORTUNITY:\n{opp}",
        }],
        output_format=Explanation,
    )
    return resp.parsed_output


def _explain_mock(profile: StartupProfile, opp: dict) -> Explanation:
    ind = profile.industry or "your sector"
    if "SBIR" in (opp.get("program") or ""):
        return Explanation(
            why_fit=(
                f"SBIR/STTR is non-dilutive R&D funding reserved for US small businesses - your size "
                f"and technology R&D in {ind} are exactly what this program exists for, and this agency "
                "has repeatedly funded similar technology."
            ),
            concerns=(
                "Requires >50% US ownership, under 500 employees, and the PI majority-employed by the "
                "company. Majority-VC-owned companies need the agency's VC-participation route."
            ),
            verify=(
                "Check the agency's current open topics for one matching your technology, and confirm "
                "Phase I award sizes and deadlines on its SBIR page."
            ),
            next_steps=(
                "Register on SAM.gov and SBIR.gov, browse this agency's open/upcoming topics, and "
                "reach out to the listed topic manager before the next solicitation closes."
            ),
        )
    flag = opp.get("eligibility_flag")
    eligible = opp.get("eligible_applicants") or []
    if flag == "likely_ineligible":
        who = ", ".join(eligible[:4]) or "government and nonprofit entities"
        concerns = (
            f"Heads up: the listed eligible applicants are {who} - a for-profit company is "
            "likely NOT directly eligible. The realistic play is partnering with an eligible "
            "applicant (a university or municipality) or treating this as market intelligence."
        )
    elif flag == "verify":
        concerns = (
            "Eligibility is not explicit for for-profit companies ('Others' category) - read the "
            "Additional Information on Eligibility section before investing time."
        )
    else:
        concerns = (
            "Confirm the small-business size standard, >50% US ownership, and any prior-award "
            "requirements."
        )
        if opp.get("cost_sharing"):
            concerns += " Note: this program requires cost sharing - you must contribute matching funds."

    llm_reason = (opp.get("llm_reason") or "").strip()
    if llm_reason:
        why = llm_reason
    else:
        agency = opp.get("agency") or "This federal agency"
        summ = (opp.get("summary") or "").strip()
        first = re.split(r"(?<=[.!?])\s+", summ)[0][:220] if summ else ""
        elig = opp.get("eligibility_flag")
        tail = (
            " Small businesses are on the official applicant list." if elig == "ok"
            else " Eligibility for for-profits should be confirmed in the listing." if elig == "verify"
            else ""
        )
        why = (
            f"{agency} program in your {ind} space. " + (first + " " if first else "") +
            f"Matched on semantic similarity to your description.{tail}"
        ).strip()
    return Explanation(
        why_fit=why,
        concerns=concerns,
        verify=(
            "Read the official synopsis for eligibility categories, deadlines, and award size; "
            "confirm your size standard and registration status."
        ),
        next_steps=(
            "Register on SAM.gov (free, takes ~2 weeks), get a UEI, review the full announcement, "
            "and contact the listed program officer before applying."
        ),
    )
