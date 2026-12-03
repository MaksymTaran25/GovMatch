"""How many programs does the local model have to read?

Reading is the slow step of a match: the model takes the candidate programs one at
a time. For each sample company this runs the pipeline once with the model reading
every candidate, then again with the read capped at the K best-scoring ones, and
counts two things: how many of the full read's fits are still shown, and how many of
the cards on its first screen (the 15 the UI opens with) are still on the first screen.

    uv run python scripts/judge_cap.py              # caps 20 40 60 80 120 200
    uv run python scripts/judge_cap.py 30 50        # other caps

Runs in this process, no server needed. It needs MongoDB with a harvested warehouse
and a local model backend, makes the Grants.gov and USAspending requests a match
makes, and stores each run in `match_runs` like any match. Verdicts are cached, so
only the first full read of a company is slow, and only that one is timed.
"""
from __future__ import annotations

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from prewarm import load_cases  # noqa: E402  (the sample companies of the UI)

from app.models import FitTier  # noqa: E402
from app.services import embeddings, index, llm, local_llm, matching  # noqa: E402

DEFAULT_CAPS = (20, 40, 60, 80, 120, 200)
FITS = (FitTier.likely, FitTier.potential)
FIRST_SCREEN = 15  # TOP_N in frontend/src/components/OpportunityMap.tsx

# Two companies that are in no sample list, so nothing about them is cached.
EXTRA = {
    "hydrogen": (
        "We're a 9-person Colorado startup developing sensor hardware and machine learning software "
        "that detects leaks in hydrogen pipelines. $300K revenue, $1.2M raised. We need $750K to $2M "
        "for R&D and field pilots with utilities."
    ),
    "idaho": (
        "We're a Boise, Idaho robotics company doing agricultural automation research. "
        "12 employees, $400K revenue. Need $1M for R&D."
    ),
}


class Reads:
    """What the model was asked during one match."""

    asked = 0      # programs handed to the judge
    fresh = 0      # of those, the ones not in the cache
    seconds = 0.0  # spent on the fresh ones

    @classmethod
    def reset(cls) -> None:
        cls.asked, cls.fresh, cls.seconds = 0, 0, 0.0


def _count_reads() -> None:
    judge, judge_one = local_llm.judge, local_llm._judge_sync

    async def counted_judge(profile, candidates):
        Reads.asked += len(candidates)
        return await judge(profile, candidates)

    def counted_one(profile_text, cand):
        t0 = time.perf_counter()
        try:
            return judge_one(profile_text, cand)
        finally:
            Reads.fresh += 1
            Reads.seconds += time.perf_counter() - t0

    local_llm.judge, local_llm._judge_sync = counted_judge, counted_one


async def _shown(profile, cap: int) -> tuple[dict[str, FitTier], set[str]]:
    """What a match shows when the model reads at most `cap` programs (0 = all):
    the posted programs given as a fit, and the federal cards of the first screen."""
    matching.JUDGE_TOP_K = cap
    Reads.reset()
    result = await matching.run_match(profile)
    fits = {o.source_id: o.fit_tier for o in result.opportunities if o.source == "grants_gov" and o.fit_tier in FITS}
    federal = [o.source_id for o in result.opportunities if o.source != "utah"]
    return fits, set(federal[:FIRST_SCREEN])


async def main(caps: tuple[int, ...]) -> None:
    await asyncio.to_thread(embeddings.warmup)
    await asyncio.to_thread(index.ensure)
    if await asyncio.to_thread(local_llm._init_backend) == "none":
        sys.exit("No local model backend (MLX or Ollama): there is nothing to cap.")
    _count_reads()
    print(f"judge: {local_llm.provider_name()}   caps: {', '.join(map(str, caps))}\n")

    kept_total = dict.fromkeys(caps, 0)
    first_total = dict.fromkeys(caps, 0)
    fits_total = screens_total = 0
    for name, text in {**load_cases(), **EXTRA}.items():
        profile, _ = llm._extract_mock(text)
        if not matching._has_rd_signal(profile):
            print(f"{name:14} no R&D signal: the model reads {matching.ADJACENT_TAIL} programs whatever the cap\n")
            continue

        t0 = time.perf_counter()
        full, first = await _shown(profile, 0)
        wall, asked, fresh, spent = time.perf_counter() - t0, Reads.asked, Reads.fresh, Reads.seconds
        likely = sum(1 for t in full.values() if t == FitTier.likely)
        timing = f"{fresh} not cached, {spent:.0f}s in the model ({spent / fresh:.2f}s each), {wall:.0f}s in all" if fresh else "all cached"
        print(f"{name:14} full read: {asked} programs ({timing}) -> {len(full)} fits, {likely} of them likely")

        fits_total += len(full)
        screens_total += len(first)
        for cap in caps:
            capped, capped_first = await _shown(profile, cap)
            kept = len(set(capped) & set(full))
            kept_likely = sum(1 for sid, t in capped.items() if t == FitTier.likely and full.get(sid) == FitTier.likely)
            extra = len(set(capped) - set(full))
            same_first = len(capped_first & first)
            kept_total[cap] += kept
            first_total[cap] += same_first
            print(
                f"{'':14} cap {cap:3}: {kept:3}/{len(full)} fits kept, {kept_likely}/{likely} likely, "
                f"{same_first:2}/{len(first)} of the first screen"
                + (f", {extra} fits not in the full read" if extra else "")
            )
        print()

    if fits_total:
        print("all companies, fits kept:   " + "   ".join(f"cap {c}: {kept_total[c]}/{fits_total}" for c in caps))
        print("all companies, first screen: " + "   ".join(f"cap {c}: {first_total[c]}/{screens_total}" for c in caps))


if __name__ == "__main__":
    asyncio.run(main(tuple(int(a) for a in sys.argv[1:]) or DEFAULT_CAPS))
