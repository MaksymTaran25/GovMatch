"""The scripts need a running stack; these are the parts of them that do not."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

import prewarm  # noqa: E402

import setup  # noqa: E402

EN_DASH = "\u2013"


def test_prewarm_sends_the_sample_texts_the_way_the_ui_does():
    """The cache is keyed on the text, so one wrong character warms it for nothing.
    The samples write their funding range with an en dash, which the earlier
    decoding turned into three other characters."""
    cases = prewarm.load_cases()
    assert len(cases) == 5
    source = prewarm.CASES_TS.read_text()
    for text in cases.values():
        assert text in source
        assert EN_DASH in text
        assert "\u00e2" not in text


def test_setup_prints_the_harvest_summary_in_one_line():
    summary = {"found": 1348, "enriched": 1340, "seconds": 35.4, "by_domain": {"energy": 93}}
    assert setup.harvest_line(json.dumps(summary, indent=2)) == "1348 programs found, 1340 stored with details (35s)"


def test_setup_says_nothing_when_the_harvester_printed_no_summary():
    assert setup.harvest_line("") == ""
    assert setup.harvest_line("Traceback (most recent call last):") == ""
    assert setup.harvest_line('{"found": 3}') == ""
