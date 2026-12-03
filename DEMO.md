# Demo walkthrough (about 3 minutes)

The script from the hackathon demo, updated to match the app as it is now.

## Before

```bash
bash scripts/check_stack.sh                         # MongoDB, backend, frontend
cd backend && uv run python scripts/verify.py       # must end "0 failed"
```

Run each company you plan to show once beforehand, or let `uv run python scripts/prewarm.py` do
it for the five sample companies. The model's verdicts are cached, so a company it has seen builds
its map in a few seconds. A new one waits about a minute while the model reads its 120 closest
programs (60 to 86 seconds on an Apple M5 Max).

## The story

**1. The problem (15 seconds).** A founder thinks in products and customers. The government
thinks in agencies, assistance listing numbers and applicant types. Founders do not find the
programs they could apply to because the two vocabularies do not meet.

**2. AI Healthcare sample (60 seconds).** Click the sample, then Continue.

- The confirm screen shows the profile read out of the text, with no form to fill in. Anything
  missing is asked here.
- While the map builds: it searches Grants.gov live, scores every stored program against the
  description, and a local model reads the closest ones.
- Open the top card: tier, relevance, award range, deadline, the model's one-line reason, and the
  four fields (why you may fit, what could disqualify you, verify before applying, next steps).
- "Who else got this money": recipients, median and in-state recipients among the 100 most recent
  awards under the program, from USAspending.
- "Small businesses eligible" comes from the official applicant types on the listing. When a
  program only funds universities or nonprofits, the card says a for-profit likely cannot apply.

**3. The sidebar (30 seconds).** "Companies like you that got funded" lists SBIR/STTR recipients
since 2018 on the same topics, in-state ones first. The SBIR pathway cards in the list are the
agencies behind those awards.

**4. The honest answer (30 seconds).** Start over, pick the Youth Marketplace sample.

- An "Honest read" card says federal grants are a weak fit for this business model.
- No green cards. SBIR funds R&D and a consumer marketplace is not R&D, so the map says so and
  points at state programs and SBA lending instead.

**5. Utah programs and the report (30 seconds).** A Utah company also gets the relevant state
programs in the sidebar. "Export report" prints the map.

**6. Extended search (optional).** From the first screen: crawl a funding site that is not on
Grants.gov (a state portal, an agency's program pages) and filter its pages in one place.

## Questions that came up

- **Where is the data from?** Grants.gov `search2` and `fetchOpportunity`, the SBIR.gov bulk
  award file (39,847 awards from 2018 to 2024, in MongoDB with a text index), USAspending v2 by
  assistance listing number, and a hand-written list of Utah programs. All public, none needs a key.
- **Where is the model?** Embeddings find candidates; a local model (Qwen3-4B) reads each
  candidate's synopsis and gives the verdict and the reason line on the card; fixed rules
  (applicant types, the R&D requirement, the foreign-affairs filter) have the last word. Nothing
  about the company is sent to a hosted model.
- **Is the eligibility answer reliable?** It is read from the applicant-type codes on each listing
  (small business is code 23) and shown as guidance. Every card says what to verify.
- **Why these sources and not more?** The assistance listing number joins a grant listing to its
  award history, which is what turns a search result into evidence. A few sources joined properly
  were worth more in two days than many sources side by side.
