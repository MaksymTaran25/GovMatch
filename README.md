# GovMatch

Describe a startup in plain English and get a map of the US federal funding it could go after:
ranked programs, a fit tier for each one, the reason behind the tier, and who was funded under the
program before.

![The map GovMatch builds for the AI healthcare sample company](docs/map.png)

Built in two days at the AI Builder Hackathon (14 to 15 August 2026) by a team of three. I wrote
the backend, the frontend and the scripts. [`server2/`](server2) is a second matcher written
mostly by my teammate Vibha; it is here as she wrote it. In December 2026 I went back over my part
of the code, fixed what a review turned up, and put tests and CI around it. What the review found
is [listed below](#what-the-review-found), because it says more about the project than a feature
list does.

## What it does

A founder writes a few sentences about the company. GovMatch reads out a profile (state, team
size, revenue, money raised, funding need, industry, technology), asks about anything it could not
find, and builds the map:

- **Posted and forecast grants** from Grants.gov, each with a tier (likely fit, potential fit,
  adjacent), a one-line reason, the award range, the deadline, and whether a for-profit company is
  on the official applicant list.
- **SBIR/STTR pathway cards** for the agencies that funded similar technology most often.
- **Who else got the money**: recipients, the median award and in-state recipients, from
  USAspending and SBIR.gov award data.
- **A plain "weak fit" answer** when the company is not what federal grants fund. A consumer
  marketplace or a bakery gets no green cards, a note saying so, and pointers to state programs and
  SBA lending instead.

Everything runs on the machine and no API key is needed. The description itself is never sent
anywhere: Grants.gov gets search keywords from a fixed table, USAspending gets program numbers.

## How a match is made

```
description
  1. profile       regular expressions and keyword tables -> structured profile, follow-up questions
  2. vocabulary    startup words -> government search keywords and SBIR topics
  3. candidates    embedding similarity against every program in the warehouse (MongoDB)
                   + a live Grants.gov search for anything posted since the last harvest
  4. reading       a local 4B model reads the best candidates one at a time -> verdict per program
  5. gates         applicant-type codes, R&D requirement, foreign-affairs and sector filters
  6. SBIR cards    award history on the same topics, per agency
  7. history       USAspending: the 100 most recent awards under each shown program
  8. explanation   why it may fit, what could disqualify, what to verify, next steps
```

1. **Profile.** `services/llm.py` pulls the fields out with regular expressions and keyword
   tables. It reads the common phrasings ("$2.5M raised", "15-person", "$500K to $2M") and nothing
   else; what it cannot find becomes a follow-up question in the UI.
2. **Vocabulary.** `services/vocab.py` maps 21 startup terms to the words a grants database uses
   ("nurse" becomes "nursing workforce", "clinical workflow").
3. **Candidates.** The harvester (`ingest/harvest.py`) keeps every posted and forecast Grants.gov
   program in MongoDB with its synopsis, award data and applicant types: 1,348 programs on 3
   December 2026. Each is embedded once (bge-small-en-v1.5 through fastembed). A match scores the
   profile against all of them and keeps everything above a cosine similarity of 0.58, at most
   400.
4. **Reading.** A local model (Qwen3-4B, through MLX on Apple Silicon or Ollama elsewhere) reads
   the synopsis and applicant list of the 120 best candidates and returns a relevance score, a
   tier, a one-line reason and whether a startup can apply. The verdict is blended 55/45 with the
   embedding score. The model may lower a tier freely and raise it by one step. A program it did
   not read can be shown as adjacent context, never as a fit. Verdicts are validated, then cached
   in MongoDB under the profile and the program text.
5. **Gates.** Deterministic rules have the last word: a program whose official applicant types
   exclude for-profit companies is not a fit, embassy and public-diplomacy grants are not a fit,
   and a company with no R&D in its description gets no fits at all, because that is what SBIR and
   most federal grants fund.
6. **SBIR pathway cards.** 39,847 SBIR/STTR awards from 2018 to 2024 are in MongoDB with a text
   index. The two agencies with the most awards on the company's topics get a card, and its tier
   comes from how many different companies won them.
7. **Award history.** For the top 15 cards, USAspending is asked for the 100 most recent awards
   under the program's assistance listing number.
8. **Explanation.** Four short fields per card, filled from the model's reason and the eligibility
   facts. No text is generated at this step.

Utah companies also see up to three of seven hand-picked Utah state programs.

## What is checked

| Check | What it covers | Result |
|---|---|---|
| `uv run pytest` | 160 unit tests of the pure functions: extraction, gates, tiers, agency names, verdict validation, the crawler's address check, harvester writes. No database, network or model. | pass, also in CI |
| `uv run python scripts/verify.py` | 87 checks against the running stack on 8 descriptions: ordering, eligibility, dates, the weak-fit answer, state handling, the warehouse queries, 3 matches in parallel. | 87 of 87 pass from a fresh clone with nothing cached (3 December 2026) |
| `uv run python scripts/judge_cap.py` | How many candidates the model has to read (below). | measured |
| CI | Backend lint and tests, Server 2's tests, frontend lint and build. | on every push |

What is **not** measured is match quality. There is no labeled set of "this company should have
been shown this program", so there is no precision or recall figure, and I do not claim one.

### How many programs the model reads

Reading is the slow step. The model takes the candidates one at a time, about half a second each
on an Apple M5 Max, so a company it had not seen before waited over three minutes while it read
400 programs. Verdicts are cached, so only a company's first query pays this.

`scripts/judge_cap.py` measures what is lost when the model reads only the candidates the
embeddings rank highest. For each company it builds the map with a full read, then again with the
read capped, and compares what is shown. Six companies with R&D in their description (four of the
UI samples and two more), against the harvest of 3 December 2026:

| Programs read | Model time, nothing cached | First-screen cards kept | Likely fits kept | All fits kept |
|---|---|---|---|---|
| 20 | 9 s | 59 of 90 | 2 of 3 | 74 of 435 |
| 40 | 18 s | 75 of 90 | 3 of 3 | 120 of 435 |
| 60 | 27 s | 82 of 90 | 3 of 3 | 165 of 435 |
| 80 | 36 s | 85 of 90 | 3 of 3 | 193 of 435 |
| **120 (default)** | **55 s** | **87 of 90** | **3 of 3** | **248 of 435** |
| 200 | 91 s | 89 of 90 | 3 of 3 | 340 of 435 |
| all (172 to 400) | 80 to 186 s | 90 of 90 | 3 of 3 | 435 of 435 |

The first screen is the 15 cards the map opens with; the rest sit behind "Show N more programs".
Up to two of the 15 are SBIR pathway cards, which do not depend on the cap. Model time for a cap
is the number of reads times 0.46 s, the mean per read in this run; the last row is measured.

- **The top of the map barely depends on the tail.** The cards that end up on the first screen
  are almost all among the 80 to 120 programs the embeddings rank highest.
- **Likely fits survive from 40 reads up.** The model can raise a tier by one step only, so a
  likely fit has to start high in the ranking. At 20 reads one of the three was missed.
- **The long list gets shorter.** The model calls a good share of whatever it reads a potential
  fit (181 of the 400 it read for the healthcare sample), programs far down the ranking
  included. With a cap those are not read, and a program that was not read is never shown as a
  fit.

The default is 120: a new company waits about a minute instead of over three (60 to 86 seconds end
to end for the five R&D companies of `verify.py`, nothing cached), and 87 of 90 first-screen cards
are the ones a full read shows. `JUDGE_TOP_K=0` reads everything.

This compares a capped map with the full one. It does not say the full one is right.

## What the review found

In December 2026 I reviewed the hackathon code by running it against real data. Each of these is
fixed, and each has a test except the `check_stack.sh` one, which is a shell script.

- **The honesty gate could be fooled by two letters.** Keywords were matched as substrings, so
  the "ai" in "raised" and "aim" made a bakery an AI company. Through the live API it got two SBIR
  pathway cards rated "likely fit", at 93.7 and 91.5. Keywords are now matched on word boundaries,
  and pathway cards are not built from the fallback keywords that fit every company.
- **180 of the 1,670 programs stored in August sat under the wrong agency.** Same cause: "epa" is
  inside "department" and "nist" inside "administration", so Homeland Security, Commerce and
  Education were counted as EPA. The department now comes from the agency code on the listing,
  which places 1,646 of the 1,670.
- **The "median award" was the median of the 100 largest awards a program ever made.** Asking
  USAspending for the most recent 100 instead (3 December 2026):

  | Assistance listing | Median, 100 largest | Median, 100 most recent |
  |---|---|---|
  | 47.084 (NSF) | $6.9M | $272K |
  | 93.226 (HHS) | $2.7M | $341K |
  | 81.049 (DOE) | $23.0M | $786K |
  | 12.431 (DOD) | $13.5M | $144K |

- **Cached verdicts were thrown away by every refresh.** Program details older than 48 hours are
  fetched again during a match, and that path cut the synopsis at 900 characters and the applicant
  list at 6 where the harvester stores 1,500 and 8. Both are part of the key a verdict is cached
  under, so a refreshed program was read by the model again. One function now fills the details in
  both places. The script that warms the cache for the sample companies also garbled the dash the
  samples use in their funding range, so it warmed the cache for text the UI never sends.
- **Model output went straight into `float()` and into the cache.** A verdict is now checked
  first: a number, one of the four tiers, a boolean, a string. Anything else is dropped and the
  program counts as unread.
- **Extended search showed empty cards and would fetch any address.** The crawler returned
  different field names than the page reads, and it followed any URL and any redirect, including
  `localhost` and the cloud metadata address. It now refuses addresses that are not on the public
  internet, checks each redirect, and returns the shape the page reads.
- **The harvester could archive the whole warehouse.** A sweep that came back empty marked every
  program as gone. A program that was listed again stayed archived for good, and one failed detail
  request blanked a stored synopsis.
- **Smaller ones.** `limit: 0` returned everything. Search text reached MongoDB as a regular
  expression. "$750 by crowdfunding" was read as 750 billion dollars and "West Virginia" as
  Virginia. The award query had the year 2026 written into it. `check_stack.sh` had a check that
  could not pass.

## Run it

You need [uv](https://docs.astral.sh/uv/), Node 20 or newer, and MongoDB (Docker, or a local
`mongod` on port 27017).

```bash
git clone https://github.com/MaksymTaran25/GovMatch.git
cd GovMatch/backend
uv run python setup.py
```

`setup.py` installs the dependencies, starts MongoDB through Docker Compose if none is running,
downloads the SBIR award data (about 370 MB) and loads it, harvests Grants.gov into the warehouse,
and fetches the embedding model (about 65 MB) and the local model (about 2.5 GB; `--no-llm` skips
it). It is safe to run again.

```bash
uv run uvicorn app.main:app --port 8000
```

```bash
cd frontend && npm install && npm run dev
```

The UI is at http://localhost:5173 and the GraphQL explorer at http://localhost:8000/graphql.
`curl localhost:8000/api/health` says which relevance model is active.

The warehouse is as fresh as the last harvest. Refresh it with
`uv run python -m app.ingest.harvest`, or schedule that nightly (`scripts/install_nightly.sh`
installs a launchd job on macOS).

**The local model by platform**

- Apple Silicon: MLX, in the same process. Nothing to install.
- Linux, Windows, Intel Mac: install [Ollama](https://ollama.com) and run `ollama pull qwen3:4b`.
- Neither: matching still works on embeddings and rules. Cards have no reason line and tiers come
  from similarity alone.

### Settings

Read from the environment or from `backend/.env`.

| Variable | Default | Meaning |
|---|---|---|
| `MONGO_URL` | `mongodb://localhost:27017` | Where the `govmatch` database is |
| `JUDGE_TOP_K` | 120 | Candidates the model reads per match; 0 reads all |
| `MAX_CANDIDATES` | 400 | Upper bound on candidates per match |
| `LOCAL_LLM` | `on` | `off` disables the model |
| `LOCAL_LLM_BACKEND` | | `ollama` forces Ollama on a Mac |
| `WAREHOUSE_FRESH_HOURS` | 48 | Older program details are fetched again during a match |
| `FASTEMBED_CACHE_PATH` | `backend/data/models` | Where the embedding model is kept |
| `GOVMATCH_HOST` | `127.0.0.1` | Address `scripts/run_server.sh` listens on |

### Optional: Claude instead of the tables

With `ANTHROPIC_API_KEY` set, profile extraction, the vocabulary step, scoring and the
explanations go to the Claude API instead (`services/llm.py`), and the company description is
sent to Anthropic. This path was written during the hackathon and has not been run since; the
default path above is the one that is tested. `LLM_PROVIDER=mock` keeps the default even when a
key is present.

## API

All data goes through GraphQL at `/graphql`.

| Query | Returns |
|---|---|
| `extract_profile(text)` | The structured profile and the follow-up questions |
| `match(profile)` | The opportunity map |
| `match_person(person)` | The same for a person or company document in any reasonable JSON shape ([example client](examples/query_person.py)) |
| `stored_opportunities(search, domain, eligibility, agency, limit)` | Programs in the warehouse |
| `sbir_awards(search, state, limit)` | Full-text search over the SBIR awards |
| `scrape_site(url, max_pages, max_depth)` | Extended search: crawl a public funding site and return its pages |
| `match_runs`, `award_history`, `harvest_runs` | What past matches and harvests stored |

## Limits

- **The profile step is pattern matching.** It reads common phrasings and misses the rest. The
  R&D gate is a keyword test too: a company that describes real research in words that are not in
  the list reads as having none, and one that uses the words loosely passes.
- **The vocabulary is 21 terms.** A company outside them (robotics, agriculture, energy storage)
  still gets grant candidates through the embeddings, but no SBIR pathway cards and no list of
  similar companies, because there are no topics to look award history up with.
- **Relevance comes from a 4B local model** whose verdicts have not been scored against human
  judgment, and it is generous: "potential fit" is a low bar. The gates catch the errors that are
  cheap to catch (wrong applicant type, no R&D); the rest is the model's opinion, which is why
  every card says what to verify.
- **Eligibility is guidance, not a determination.** It comes from the applicant-type codes on the
  listing and a pattern over the synopsis.
- **Award history is a sample**: the 100 most recent awards of a program, not all of them.
- **Data is as fresh as the last harvest**, and the SBIR awards end in 2024.
- **No login.** The API is meant for one machine: it stores every submitted profile and returns
  them through `match_runs`. Do not put it on a public address.
- **The crawler's address check is not a sandbox.** It refuses local and private addresses and
  checks redirects, but resolves a host name separately from the request. It does not read
  `robots.txt`.
- **Utah programs are a hand-written list** from August 2026.
- **`server2/` works on mock data.** Its own tests pass; I did not review or change its code.

## Repository

```
backend/
  app/services/     matching.py (the pipeline), llm.py, local_llm.py, vocab.py, eligibility.py,
                    grants_gov.py, usaspending.py, sbir.py, scraper.py, store.py, ...
  app/ingest/       harvest.py (Grants.gov sweep), sbir_ingest.py (award CSV -> MongoDB)
  app/gql.py        the GraphQL schema
  scripts/          verify.py, judge_cap.py, prewarm.py, launchd installers
  tests/            unit tests
frontend/           React + TypeScript + Vite
server2/            the second matcher (FastAPI, mock data)
examples/           a client for match_person
scripts/            check_stack.sh
```

## Team

Max (backend, frontend, data pipeline), Vibha (`server2/`), James (the site crawler that
Extended search grew out of). AI Builder Hackathon, August 2026.

## License

[MIT](LICENSE).
