"""A verdict is model output: it is checked before the pipeline or the cache sees it."""
import pytest

from app.services import local_llm as L

GOOD = '{"relevance": 82, "fit_tier": "likely_fit", "startup_can_apply": true, "reason": "Funds exactly this."}'


def test_a_well_formed_reply():
    assert L._parse(GOOD) == {
        "relevance": 82.0, "fit_tier": "likely_fit", "startup_can_apply": True, "reason": "Funds exactly this.",
    }


def test_thinking_and_chatter_around_the_object_are_ignored():
    assert L._parse(f"<think>Is it a fit? {{maybe}}</think>\nHere you go: {GOOD} Hope that helps.") == L._parse(GOOD)


def test_a_reply_cut_off_mid_sentence_keeps_what_arrived():
    v = L._parse('{"relevance": 64, "fit_tier": "potential_fit", "startup_can_apply": false, "reason": "Cut off mid sen')
    assert v == {"relevance": 64.0, "fit_tier": "potential_fit", "startup_can_apply": False, "reason": "Cut off mid sen"}


@pytest.mark.parametrize(
    "raw",
    [
        "no json here",
        "[1, 2, 3]",
        '{"relevance": "high", "fit_tier": "likely_fit"}',      # not a number
        '{"relevance": null, "fit_tier": "adjacent"}',
        '{"relevance": true, "fit_tier": "adjacent"}',          # a boolean is not a score
        '{"relevance": 70, "fit_tier": "great_fit"}',           # not one of the four tiers
        '{"relevance": 70}',
        '{"fit_tier": "adjacent"}',
    ],
)
def test_anything_else_is_not_a_verdict(raw):
    assert L._parse(raw) is None


def test_values_are_brought_into_range():
    v = L.normalize({"relevance": 250, "fit_tier": "adjacent", "startup_can_apply": "false", "reason": 5})
    assert v == {"relevance": 100.0, "fit_tier": "adjacent", "startup_can_apply": False, "reason": ""}
    assert L.normalize({"relevance": -3, "fit_tier": "not_a_fit"})["relevance"] == 0.0
    assert L.normalize({"relevance": "71", "fit_tier": "adjacent"})["relevance"] == 71.0
    assert len(L.normalize({"relevance": 1, "fit_tier": "adjacent", "reason": "x" * 999})["reason"]) == L.REASON_MAX


def test_silence_on_eligibility_does_not_count_against_a_program():
    assert L.normalize({"relevance": 50, "fit_tier": "adjacent"})["startup_can_apply"] is True


def test_normalize_rejects_non_objects():
    for v in (None, "likely_fit", 82, ["relevance", 82]):
        assert L.normalize(v) is None


def test_cache_key_changes_with_what_the_model_would_read():
    cand = {"source_id": "gg-1", "summary": "Funds water sensors.", "eligible_applicants": ["Small businesses"], "eligibility_flag": "ok"}
    key = L._cache_key("profile", cand)
    assert key == L._cache_key("profile", dict(cand))
    assert key != L._cache_key("another profile", cand)
    assert key != L._cache_key("profile", {**cand, "summary": "Funds water research."})
    assert key != L._cache_key("profile", {**cand, "eligibility_flag": "verify"})


def test_the_prompt_states_eligibility_in_words():
    prompt = L._prompt_for("{}", {"title": "T", "agency": "A", "eligibility_flag": "likely_ineligible", "summary": "S"})
    assert "Small business may apply: NO" in prompt
    assert "Eligible applicants (official, authoritative): not stated" in prompt
