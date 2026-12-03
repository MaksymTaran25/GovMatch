import pytest

from app.services.textmatch import any_stem, has_stem, has_word


@pytest.mark.parametrize(
    "text, needle",
    [
        ("we raised money and aim high", "ai"),       # the letters, not the word
        ("Department of Homeland Security", "epa"),
        ("Small Business Administration", "nist"),
        ("National Endowment for the Arts", "dow"),
        ("a detailed plan", "ai"),
    ],
)
def test_letters_inside_a_word_are_not_the_word(text, needle):
    assert not has_word(text, needle)
    assert not has_stem(text, needle)


@pytest.mark.parametrize(
    "text, needle",
    [
        ("AI-powered software", "ai"),
        ("we use AI.", "ai"),
        ("Funded by the EPA (Region 8)", "epa"),
        ("DOC-NIST", "nist"),
        ("R&D and pilots", "r&d"),
        ("the U.S. Mission to India", "u.s. mission"),
    ],
)
def test_whole_words_are_found_in_any_case_and_next_to_punctuation(text, needle):
    assert has_word(text, needle)


def test_a_stem_matches_the_start_of_a_word_only():
    assert has_stem("advanced manufacturing", "manufactur")
    assert has_stem("Cybersecurity startup", "cyber")
    assert not has_stem("biosensors", "sensor")


def test_a_short_needle_is_never_a_stem():
    assert not has_stem("we aim to grow", "ai")
    assert not has_stem("air quality", "ai")
    assert has_stem("an app for parents", "app")
    assert not has_stem("we apply machine learning", "app")


def test_empty_needle_matches_nothing():
    assert not has_word("anything", "")
    assert not has_stem("anything", "  ")


def test_any_stem():
    assert any_stem("produced water treatment", ("oil and gas", "produced water"))
    assert not any_stem("soil health and gasket design", ("oil", "gas"))
