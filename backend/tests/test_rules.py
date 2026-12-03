"""Smaller rule modules: eligibility, vocabulary, person documents, award stats, Utah."""
import asyncio

import pytest

from app.services import eligibility, person, usaspending, utah, vocab

SMALL_BUSINESS = {"id": "23", "description": "Small businesses"}
FOR_PROFIT = {"id": "22", "description": "For profit organizations other than small businesses"}
UNIVERSITY = {"id": "06", "description": "Public and State controlled institutions of higher education"}
OTHERS = {"id": "25", "description": 'Others (see text field entitled "Additional Information on Eligibility")'}


# ---- eligibility

def test_applicant_codes_decide_the_flag():
    assert eligibility.evaluate([SMALL_BUSINESS, UNIVERSITY]) == ("ok", ["Small businesses", "Public universities"])
    assert eligibility.evaluate([FOR_PROFIT])[0] == "ok"
    assert eligibility.evaluate([OTHERS])[0] == "verify"
    assert eligibility.evaluate([UNIVERSITY])[0] == "likely_ineligible"
    assert eligibility.evaluate([]) == ("verify", [])


def test_both_spellings_of_for_profit_get_the_short_label():
    assert eligibility.evaluate([FOR_PROFIT])[1] == ["For-profit organizations"]
    hyphenated = {"id": "22", "description": "For-profit organizations other than small businesses"}
    assert eligibility.evaluate([hyphenated])[1] == ["For-profit organizations"]


def test_a_synopsis_that_names_only_institutions_tightens_the_flag():
    """The listing below carries the small-business code, and its own text invites
    institutions only. This one is taken from the warehouse (gg-355855)."""
    synopsis = "This Notice of Funding Opportunity (NOFO) invites eligible academic or research institutions to apply."
    flag, descs = eligibility.evaluate([SMALL_BUSINESS, UNIVERSITY], synopsis)
    assert flag == "likely_ineligible"
    assert descs[0] == "Institutions (per synopsis)"


def test_a_synopsis_that_also_names_businesses_does_not():
    synopsis = "Open to universities, nonprofits and small businesses with relevant experience."
    assert eligibility.evaluate([OTHERS], synopsis)[0] == "verify"
    assert eligibility.evaluate([SMALL_BUSINESS], synopsis)[0] == "ok"


def test_a_synopsis_never_loosens_the_flag():
    assert eligibility.evaluate([UNIVERSITY], "Small businesses and SBIR firms welcome.")[0] == "likely_ineligible"


# ---- vocabulary

def test_translate_reads_domains_at_word_starts():
    keywords, agencies, naics = vocab.translate("AI-powered threat detection for cybersecurity teams")
    assert keywords[:2] == ["artificial intelligence", "machine learning"]
    assert "cybersecurity" in keywords
    assert "DHS" in agencies and "541512" in naics


def test_translate_limits_what_it_returns():
    everything = " ".join(vocab.DOMAIN_KEYWORDS)
    keywords, agencies, naics = vocab.translate(everything)
    assert (len(keywords), len(agencies), len(naics)) == (8, 6, 6)
    assert len(set(keywords)) == 8


def test_generic_means_only_the_fallback_keywords():
    assert vocab.is_generic(list(vocab.GENERIC_KEYWORDS))
    assert vocab.is_generic([])
    assert not vocab.is_generic(["water resources", *vocab.GENERIC_KEYWORDS])


# ---- person documents sent by other processes

@pytest.mark.parametrize(
    "value, state",
    [
        ("Provo, Utah", "UT"), ("Charleston, WV", "WV"), ("West Virginia", "WV"), ("Virginia", "VA"),
        ("ohio", "OH"), ("Paris", None), ("123 Main St, Boise ID 83702", "ID"),
    ],
)
def test_person_state(value, state):
    assert person._state(value) == state


@pytest.mark.parametrize(
    "value, expected",
    [
        ("$500K-$2M", (500_000, 2_000_000)),
        ("250k to 1m", (250_000, 1_000_000)),
        ("1M – 3M", (1_000_000, 3_000_000)),
        ("$2M", (None, 2_000_000)),
        ({"min": "100k", "max": "400k"}, (100_000, 400_000)),
        ([50_000, 75_000], (50_000, 75_000)),
    ],
)
def test_person_money_range(value, expected):
    assert person._money_range(value) == expected


def test_structured_fields_override_what_the_text_says():
    doc = {
        "about": "We build sensor hardware and AI analytics for municipal water utilities in Utah. 5 employees.",
        "location": "Boise, Idaho", "team_size": "11 people", "annual_revenue": "$600K",
        "total_funding": "1.2M", "looking_for": "$500K - $2.5M", "tags": ["water", "sensors"],
    }
    p = asyncio.run(person.to_profile(doc))
    assert (p.state, p.employees, p.revenue_usd, p.capital_raised_usd) == ("ID", 11, 600_000, 1_200_000)
    assert (p.capital_need_min_usd, p.capital_need_max_usd) == (500_000, 2_500_000)
    assert p.technology == ["water", "sensors"]
    assert p.industry == "Water technology"


# ---- award history from USAspending

def test_the_award_search_asks_for_the_most_recent_awards():
    """Sorted by amount, the page held the largest awards ever made and their median
    was shown as a typical award."""
    payload = usaspending._payload(["47.084"], year=2027, years_back=4, limit=100)
    assert (payload["sort"], payload["order"]) == ("Start Date", "desc")
    assert payload["filters"]["time_period"] == [{"start_date": "2023-10-01", "end_date": "2027-12-31"}]
    assert payload["sort"] in payload["fields"]


def test_award_stats():
    rows = [
        {"Recipient Name": "ACME LABS", "Award Amount": 100.0, "Start Date": "2026-01-05", "Place of Performance State Code": "CA"},
        {"Recipient Name": "ACME LABS", "Award Amount": 300.0, "Start Date": "2025-03-01", "Place of Performance State Code": "CA"},
        {"Recipient Name": "WASATCH SENSORS", "Award Amount": 200.0, "Start Date": "2024-07-01", "Place of Performance State Code": "UT"},
    ]
    stats = usaspending._stats_from(rows, "UT")
    assert (stats.similar_companies, stats.total_awarded_usd, stats.median_award_usd) == (2, 600.0, 200.0)
    assert stats.in_state_recipients == 1
    assert stats.sample_recipients[0] == {"name": "Wasatch Sensors", "agency": "", "amount": 200.0, "year": 2024, "program": ""}
    assert usaspending._stats_from([], "UT") is None


# ---- Utah programs

def test_utah_programs_follow_the_kind_of_company():
    ids = lambda text: [o.source_id for o in utah.match_programs(text, None)]  # noqa: E731
    assert ids("lightweight aerospace components") == ["utah-impact", "utah-custom-fit", "utah-edtif"]
    assert ids("We make an app.") == ["utah-innovation-fund", "utah-ssbci"]
    assert ids("We raised money for our bakery and aim high") == ["utah-ssbci", "utah-innovation-fund"]
    assert "utah-step" in ids("We export sensors to international buyers")
