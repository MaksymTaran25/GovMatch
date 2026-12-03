"""What gets written to and asked of MongoDB, checked without a database."""
import pytest

from app import gql
from app.ingest import harvest
from app.models import Opportunity
from app.services import store


def opp(**kw):
    return Opportunity(source="grants_gov", source_id="gg-1", title="Water Sensors Research", **kw)


# ---- harvester

def test_an_empty_or_small_sweep_archives_nothing():
    """A sweep that comes back empty would otherwise archive the whole warehouse."""
    assert not harvest._sweep_looks_complete(found=0, held=1668)
    assert not harvest._sweep_looks_complete(found=700, held=1668)
    assert harvest._sweep_looks_complete(found=1600, held=1668)
    assert harvest._sweep_looks_complete(found=40, held=0)   # the first sweep ever


def test_a_program_whose_details_failed_keeps_the_stored_ones():
    doc = harvest._stored_doc(opp(), ["water_environment"], enriched=False, now="2026-12-01T00:00:00+00:00")
    assert not set(doc) & {"summary", "eligibility_flag", "eligible_applicants", "award_ceiling_usd", "close_date"}
    assert "harvested_at" not in doc
    assert (doc["title"], doc["domains"]) == ("Water Sensors Research", ["water_environment"])


def test_an_enriched_program_is_stored_whole():
    doc = harvest._stored_doc(opp(summary="Funds sensors."), [], enriched=True, now="2026-12-01T00:00:00+00:00")
    assert (doc["summary"], doc["harvested_at"], doc["fit_tier"]) == ("Funds sensors.", "2026-12-01T00:00:00+00:00", "adjacent")


def test_domain_tags_from_keywords():
    o = opp(summary="Precision agriculture and robotics for rural development.")
    assert harvest._tag_by_keywords(o) == ["agriculture", "sensors_iot"]


# ---- reads

class FakeCollection:
    def __init__(self):
        self.query = None
        self.limited_to = None

    def find(self, query, projection=None):
        self.query = query
        return self

    def sort(self, *a):
        return self

    def limit(self, n):
        self.limited_to = n
        return []


def test_search_text_is_matched_literally(monkeypatch):
    col = FakeCollection()
    monkeypatch.setattr(store, "_db", lambda: type("DB", (), {"opportunities": col})())
    store.stored_opportunities("c++ (beta", 20, agency="U.S. Dept")
    patterns = [list(clause.values())[0]["$regex"] for clause in col.query["$or"]]
    assert patterns == [r"c\+\+\ \(beta"] * 3
    assert col.query["agency"]["$regex"] == r"U\.S\.\ Dept"
    assert col.limited_to == 20


@pytest.mark.parametrize("asked, most, given", [(20, 500, 20), (0, 500, 1), (-5, 100, 1), (10_000, 50, 50)])
def test_page_sizes_are_clamped(asked, most, given):
    """0 means "no limit" to MongoDB, so it is never passed through."""
    assert gql._clamp(asked, most) == given


def test_schema_exposes_the_queries_the_frontend_and_scripts_use():
    fields = {f.name for f in gql.schema.get_type_by_name("Query").fields}
    assert {"extract_profile", "match", "match_person", "scrape_site", "stored_opportunities",
            "sbir_awards", "match_runs", "award_history", "harvest_runs"} <= fields
