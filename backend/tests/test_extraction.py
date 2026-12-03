"""Profile extraction without a language model (`llm._extract_mock`)."""
import pytest

from app.services import llm

from . import cases


def extract(text):
    profile, followups = llm._extract_mock(text)
    return profile, [f.field for f in followups]


@pytest.mark.parametrize(
    "token, dollars",
    [
        ("$2.5M", 2_500_000), ("750k", 750_000), ("$750", 750), ("1,200,000", 1_200_000),
        ("3 million", 3_000_000), ("$1M.", 1_000_000), ("$1.5 million,", 1_500_000),
        ("2b", 2_000_000_000), ("lots", 0), ("$5 by", 0),
    ],
)
def test_money(token, dollars):
    assert llm._money(token) == dollars


def test_healthcare_case():
    p, missing = extract(cases.HEALTHCARE)
    assert (p.state, p.employees) == ("UT", 15)
    assert (p.capital_raised_usd, p.revenue_usd) == (2_500_000, 1_000_000)
    assert (p.capital_need_min_usd, p.capital_need_max_usd) == (500_000, 2_000_000)
    assert p.industry == "Healthcare technology"
    assert p.technology == ["AI", "Software"]
    assert missing == []


def test_idaho_case_reads_the_state_from_its_name():
    p, _ = extract(cases.IDAHO)
    assert (p.state, p.employees, p.revenue_usd) == ("ID", 12, 400_000)


def test_vague_input_asks_for_every_critical_field():
    _, missing = extract(cases.VAGUE)
    assert set(missing) == {"state", "employees", "capital_need_max_usd", "industry"}


def test_bakery_has_no_technology():
    """"raised" and "aim" contain the letters "ai"; that is not artificial intelligence."""
    p, _ = extract(cases.BAKERY)
    assert p.technology == []
    assert p.industry is None
    assert p.state == "OH"


def test_a_unit_letter_must_end_the_number():
    """"$750 by crowdfunding" is 750 dollars, not 750 billion."""
    p, _ = extract(cases.BAKERY)
    assert p.capital_raised_usd == 750


def test_a_range_of_people_is_not_a_funding_need():
    p, _ = extract(cases.BAKERY)
    assert p.capital_need_max_usd is None
    p, _ = extract("We have 10 to 20 employees and need $50,000 to $80,000 for equipment.")
    assert (p.capital_need_min_usd, p.capital_need_max_usd) == (50_000, 80_000)


@pytest.mark.parametrize("dash", ["-", " - ", "\u2013", "\u2014", " to "])
def test_a_funding_range_in_any_spelling(dash):
    p, _ = extract(f"Looking for $500K{dash}$2M of non-dilutive capital.")
    assert (p.capital_need_min_usd, p.capital_need_max_usd) == (500_000, 2_000_000)


@pytest.mark.parametrize(
    "text, state",
    [
        ("a startup in West Virginia", "WV"), ("based in Virginia", "VA"),
        ("New Mexico water tech", "NM"), ("we love Washington state", "WA"),
        ("we make maintenance software", None),  # "maine" is not in "maintenance"
        ("an Indiana company", "IN"), ("operating in Indian Country", None),
    ],
)
def test_state_names_are_whole_words(text, state):
    assert extract(text)[0].state == state
