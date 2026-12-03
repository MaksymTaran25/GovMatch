"""The deterministic rules of the matching pipeline: gates, tiers, bands, agency names."""
import pytest

from app.models import FitTier, HistoricalStats, Opportunity, StartupProfile
from app.services import matching as m
from app.services import vocab

from . import cases


def opp(tier=FitTier.adjacent, score=50.0, **kw):
    kw.setdefault("source", "grants_gov")
    kw.setdefault("source_id", f"gg-{id(kw)}")
    kw.setdefault("title", "A program")
    return Opportunity(fit_tier=tier, score=score, **kw)


# ---- the R&D signal: the gate that keeps a non-R&D business from being shown fits

@pytest.mark.parametrize("text", [cases.HEALTHCARE, cases.MANUFACTURING, cases.WATER, cases.CYBER, cases.IDAHO])
def test_rd_companies_have_the_signal(text):
    assert m._has_rd_signal(StartupProfile(description=text))


@pytest.mark.parametrize("text", [cases.YOUTH, cases.VAGUE, cases.BAKERY])
def test_non_rd_companies_do_not(text):
    assert not m._has_rd_signal(StartupProfile(description=text))


def test_a_consumer_business_needs_three_rd_terms():
    marketplace = "A marketplace for parents. "
    assert not m._has_rd_signal(StartupProfile(description=marketplace + "We do research on sensors."))
    assert m._has_rd_signal(StartupProfile(description=marketplace + "We do research on sensors and hold a patent."))


def test_the_extracted_technology_counts_toward_the_signal():
    assert m._has_rd_signal(StartupProfile(description="We sell things.", technology=["AI"]))


# ---- SBIR pathway cards

def test_sbir_card_tier_follows_award_history():
    assert m._sbir_card_fit(60, rd=True) == (75.5, FitTier.likely, "ok")
    assert m._sbir_card_fit(10, rd=True)[1] == FitTier.potential
    assert m._sbir_card_fit(3, rd=True)[1] == FitTier.adjacent
    assert m._sbir_card_fit(10_000, rd=True)[0] == 92.0


def test_sbir_card_is_never_a_fit_without_rd():
    score, tier, flag = m._sbir_card_fit(500, rd=False)
    assert (tier, flag) == (FitTier.adjacent, "verify")
    assert score <= 48.0


def test_fallback_keywords_are_recognized_as_generic():
    """run_match skips the SBIR lookups for these: award history found with words
    that fit every company is not history of similar companies."""
    for text in (cases.BAKERY, cases.VAGUE):
        keywords, agencies, _ = vocab.translate(text)
        assert vocab.is_generic(keywords) and agencies == []
    keywords, agencies, _ = vocab.translate(cases.WATER)
    assert not vocab.is_generic(keywords)
    assert "water resources" in keywords and "EPA" in agencies


# ---- which candidates the local model reads

def test_judged_slice(monkeypatch):
    opps = [opp() for _ in range(100)]
    monkeypatch.setattr(m, "JUDGE_TOP_K", 40)
    assert m._judged_slice(opps, rd=True) == opps[:40]
    assert m._judged_slice(opps, rd=False) == opps[: m.ADJACENT_TAIL]
    monkeypatch.setattr(m, "JUDGE_TOP_K", 0)
    assert m._judged_slice(opps, rd=True) == opps


# ---- tiers and scores

def test_the_model_may_demote_freely_but_promote_one_step():
    r = m._reconcile_tier
    assert r(FitTier.likely, FitTier.not_fit) == FitTier.not_fit
    assert r(FitTier.likely, FitTier.adjacent) == FitTier.adjacent
    assert r(FitTier.adjacent, FitTier.likely) == FitTier.potential
    assert r(FitTier.potential, FitTier.likely) == FitTier.likely
    assert r(FitTier.potential, FitTier.potential) == FitTier.potential


def test_a_score_stays_inside_its_tier_band():
    for tier, (low, high) in m._BANDS.items():
        assert m._band_score(tier, 0) == low
        assert m._band_score(tier, 100) == high
        assert m._band_score(tier, 250) == high
        assert m._band_score(tier, -5) == low
    assert m._band_score(FitTier.adjacent, 90) < m._band_score(FitTier.potential, 10)


def test_select_shows_every_real_fit_and_pads_only_a_thin_result():
    fits = [opp(FitTier.likely) for _ in range(7)] + [opp(FitTier.potential) for _ in range(3)]
    adjacent = [opp(FitTier.adjacent) for _ in range(9)]
    assert m._select(fits + adjacent) == fits
    assert m._select(fits[:2] + adjacent) == fits[:2] + adjacent[: m.MIN_SHOWN - 2]
    assert m._select([opp(FitTier.not_fit)]) == []


# ---- agency names

@pytest.mark.parametrize(
    "name, short",
    [
        ("Department of Homeland Security", "DHS"),     # "epa" sits inside "department"
        ("Department of Commerce", "DOC"),
        ("Department of Education", "ED"),
        ("Department of Agriculture", "USDA"),
        ("Department of Transportation", "DOT"),
        ("Small Business Administration", "SBA"),       # "nist" sits inside "administration"
        ("Environmental Protection Agency", "EPA"),
        ("National Institutes of Health", "HHS"),
        ("Department of War", "DOD"),
        ("Dept of the Army -- Materiel Command", "DOD"),
        ("National Aeronautics and Space Administration", "NASA"),
        ("U.S. National Science Foundation", "NSF"),
    ],
)
def test_agency_names_fold_into_their_department(name, short):
    assert m._canon_agency(name)[0] == short


def test_an_unknown_agency_keeps_its_own_name():
    """"dow" sits inside "endowment"; the endowments are not the Department of War."""
    for name in ("National Endowment for the Humanities", "National Endowment for the Arts", "Denali Commission"):
        assert m._canon_agency(name) == (name, name)
    assert m._canon_agency("") == ("", "")


@pytest.mark.parametrize(
    "name, code, short",
    [
        ("Centers for Disease Control and Prevention - ERA", "HHS-CDC-ERA", "HHS"),
        ("Bureau of Land Management", "DOI-BLM", "DOI"),
        ("Office of Naval Research", "DOD-ONR", "DOD"),
        ("Bureau of Justice Assistance", "USDOJ-OJP-BJA", "DOJ"),
        ("Office of Science", "PAMS-SC", "DOE"),
        ("U.S. Dept. of Treasury RESTORE Act Program", "USDOT-GCR", "U.S. Dept. of Treasury RESTORE Act Program"),
    ],
)
def test_the_agency_code_names_the_department(name, code, short):
    assert m._canon_agency(name, code)[0] == short


def test_summary_counts_departments_not_sub_agencies():
    opps = [
        opp(FitTier.likely, agency="National Institutes of Health", agency_code="HHS-NIH11", award_ceiling_usd=500_000),
        opp(FitTier.likely, agency="Food and Drug Administration", agency_code="HHS-FDA", award_ceiling_usd=250_000),
        opp(FitTier.potential, agency="U.S. National Science Foundation", agency_code="NSF"),
        opp(FitTier.potential, source="utah", agency="Utah Innovation Fund"),
    ]
    s = m._summarize(opps, "")
    assert (s.high_potential, s.agencies, s.total_potential_value_usd) == (2, 2, 750_000)


# ---- gates on single programs

def test_oil_and_gas_program_is_a_mismatch_unless_the_company_is_in_that_sector():
    program = opp(title="Produced Water Treatment for Oil and Gas Operations")
    assert m._sector_mismatch(program, "sensors for municipal water loss")
    assert m._sector_mismatch(program, "soil sensors and gasket monitoring")   # not "oil", not "gas"
    assert not m._sector_mismatch(program, "leak detection for oil pipelines")
    assert not m._sector_mismatch(opp(title="Municipal Water Infrastructure"), "sensors for municipal water loss")


def test_foreign_affairs_programs_are_recognized_by_name_or_code():
    assert m._is_foreign_affairs(opp(agency="U.S. Mission to Albania", title="Small Grants"))
    assert m._is_foreign_affairs(opp(agency="Bureau of African Affairs", agency_code="DOS-AF", title="AI Workshop"))
    assert not m._is_foreign_affairs(opp(agency="National Science Foundation", title="AI Research Institutes"))


# ---- details from Grants.gov

DETAILS = {
    "synopsis": {
        "awardFloor": "50,000", "awardCeiling": "250000", "estimatedFunding": "2000000", "numberOfAwards": "8",
        "costSharing": "Yes", "synopsisDesc": "<p>Funds <b>small\n  business</b> R&amp;D.</p>",
        "responseDateStr": "2026-08-20-00-00-00",
        "applicantTypes": [{"id": "23", "description": "Small businesses"}],
    }
}


def test_enrich_reads_a_grants_gov_record():
    o = opp()
    m.enrich(o, DETAILS)
    assert (o.award_floor_usd, o.award_ceiling_usd, o.expected_awards) == (50_000, 250_000, 8)
    assert o.cost_sharing is True
    assert o.summary == "Funds small business R&D."
    assert o.close_date == "08/20/2026"
    assert (o.eligibility_flag, o.eligible_applicants) == ("ok", ["Small businesses"])


def test_enrich_keeps_the_stored_synopsis_when_the_record_has_none():
    o = opp(summary="The synopsis the harvester stored.")
    m.enrich(o, {"synopsis": {"awardCeiling": "100000"}})
    assert o.summary == "The synopsis the harvester stored."


def test_enrich_cuts_the_synopsis_at_one_length():
    """A verdict is cached under the stored synopsis: two cuts would mean two keys."""
    o = opp()
    m.enrich(o, {"synopsis": {"synopsisDesc": "x" * 5000}})
    assert len(o.summary) == m.SUMMARY_MAX


def test_agency_map_folds_opportunities_and_awards():
    opps = [
        opp(FitTier.likely, title="Cyber R&D", agency="Department of Homeland Security - FEMA", agency_code="DHS-DHS"),
        opp(FitTier.potential, source="sbir", agency="Department of Homeland Security",
            history=HistoricalStats(similar_companies=12)),
    ]
    rows = [{"agency": "Department of Homeland Security"}] * 4 + [{"agency": "Department of Defense"}] * 3
    entries = {e.short: e for e in m._agency_map(opps, rows)}
    assert set(entries) == {"DHS", "DOD"}
    assert (entries["DHS"].open_opportunities, entries["DHS"].similar_awards_since_2018) == (2, 4)
    assert entries["DHS"].note == "e.g. Cyber R&D"
