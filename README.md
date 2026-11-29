# AI Political Contributions

**This project was a test built with Muse.**

It pulls Federal Election Commission (FEC) contribution data linked to OpenAI and Anthropic, and publishes a summary website comparing the two firms: https://wmk2114.github.io/ai-political-contributions/

## Headline findings (2022–2026, FEC by-employer aggregates)

| | OpenAI-linked donors | Anthropic-linked donors |
|---|---|---|
| Total given | $27,568,414 | $17,810,468 |
| Contributions | 1,979 | 3,385 |
| 2026 alone | $26,470,679 | $17,675,969 |

The two firms differ sharply in *how* the money moves:

- **OpenAI's 2026 total is 94% two gifts from one person.** Greg Brockman, OpenAI's President and Co-founder, gave $12.5 million to MAGA Inc. and $12.5 million to the super PAC Leading the Future, both on September 12, 2025. Without those two gifts, OpenAI-linked giving in 2026 would be about $1.5 million.
- **Anthropic's money is spread out.** Its largest recipient is the super PAC Public First ($3.15 million across 6 donors, including $1 million from CEO Dario Amodei), then Project 218 ($935,000). It gave to both parties' Senate arms — NRSC about $680,000 and DSCC about $366,000 — and its identifiable party giving is far more bipartisan than OpenAI's.
- **Anthropic has its own PAC; OpenAI does not.** The Anthropic PBC Political Action Committee (C00946111) took in $403,937 in 2026 and disbursed $321,669, including $15,000 each to the DCCC, DSCC, NRSC, and NRCC. No committee under OpenAI's name exists in the FEC data.

## Files

- `fetch_fec.py` — pulls the raw itemized Schedule A data (2022, 2024, 2026) via the OpenFEC API. Uses the public `DEMO_KEY` unless `FEC_API_KEY` is set. Per-committee Schedule A pulls are cached in `data/cache/` so a re-run skips committees already fetched.
- `build_corrected_summary.py` — builds the corrected `data/summary.json` from the FEC's by-employer aggregates (see Methodology below).
- `docs/index.html` — the summary website (GitHub Pages, served from `/docs`).
- `data/summary.json` — corrected totals by cycle, committee type, and party; top recipients; affiliated PACs; notable donations.
- `data/by_employer.json` — the FEC by-employer aggregates the summary is built from.
- `data/contributions.csv` — the compact itemized dataset: 6,751 Schedule A contributions (one row each) as pulled, with donor, employer, amount, date, committee, and memo fields. 42 rows for the employer strings "OPENAIR ACADEMY" (32 gifts, $96.50) and "OPENAIR" (10 gifts, $190.50) were removed in a November 29 revision — those are different entities, not OpenAI (see Methodology).
- `data/affiliated_pacs.json` — affiliated PAC activity, including Schedule B disbursements and committee totals.
- `data/committees.json` / `data/candidates.json` — committee and candidate details (type, party) used to classify recipients.

The full verbose OpenFEC JSON dumps (`openai_contributions.json`, `anthropic_contributions.json`, ~35 MB combined) are retained locally and not pushed to this repo because they exceed the push size limit; `data/contributions.csv` contains the same contributions in compact form.

## Methodology notes

- **Headline totals use the FEC's Schedule A by-employer aggregates**, re-fetched per cycle. A raw per-committee Schedule A pull double-counts donations earmarked through conduits (ActBlue, WinRed, Zinc Collective, Democracy Engine): the conduit reports the donation ("EARMARKED FOR X") and the ultimate recipient reports it again ("* EARMARKED CONTRIBUTION"). The raw pull put Anthropic's 2026 total at $22.3 million and credited $4.4 million of it to ActBlue itself; the FEC aggregate, which counts each donation once at its ultimate recipient, is $17.7 million. The by-employer aggregate matches the itemized data exactly for about 98% of committees — the only exceptions are the conduits themselves.
- Employer strings are self-reported by donors, so variants exist (e.g. "OPENAI", "OPENAI OPCO LLC", "ANTHROPIC", "ANTHROPIC PBC"). The API's employer match catches variants; rows are deduplicated by FEC `sub_id`.
- **Employer-name judgments (November 29 revision).** The itemized pull was audited string by string. Excluded as not the company: "OPENAIR ACADEMY" (32 gifts, $96.50) and "OPENAIR" (10 gifts, $190.50) — different entities that the API's text match swept in; both are removed from `data/contributions.csv`. Retained as genuine OpenAI entities: OPENAI, OPENAI LP, OPENAI OPCO LLC, OPENAI GROUP PBC (the restructured for-profit public benefit corporation), OPENAI, INC. Flagged as unverified: "OPENAI FOUNDATION" (7 gifts, $6,700) — no entity by that name could be verified; it is retained in the FEC-computed aggregate (which cannot be recomputed here) and flagged here. The excluded rows total $287, so their effect on the $27.57M OpenAI headline is at most $287. Anthropic's odd variants were audited the same way and retained — e.g. "ANTHROPIC FELLOWS PROGRAM" ($7,000), "ANTHROPIC, MACHINE LEARNING" ($3,500), "ANTHROPICAI" ($3,500) — all plausibly Anthropic-affiliated people, all immaterial in size.
- **Cross-check against the earlier `anthropic-giving` repo (November 17, 2026).** That project pulled the same source — OpenFEC Schedule A, same cycles, same employer coverage — with an R script, and its totals are *smaller*, not bigger, than this repo's: raw $16,398,423 (2,960 rows) and memo-code-X-excluded $14,280,146 (2,471 rows), versus $22,520,503 raw (4,394 rows) and $17,810,468 by-employer aggregate here. The gap is a coverage gap in the older pull, not new filings: 1,503 rows worth $6,180,357 in this repo's pull all carry receipt dates on or before November 17, so they existed when the older pull ran and were missed — most likely pagination over the large date-sorted result set; the per-committee pull used here caught them. Conversely, 69 rows ($58,276, 0.3%) in the older pull are absent here, mostly small ActBlue memo rows, likely amended filings. The two projects also de-duplicate differently: the older script drops memo-code-X rows ($2,753,527 of them in the November 28 pull), while this repo uses the FEC's by-employer aggregates. Memo-X exclusion is an approximation — it leaves about $1.96M of double-counted donations whose conduit rows are not memo-coded, and it also strips $9,719 of 2024 memo entries that the FEC aggregate counts (the 2024 aggregate equals the raw 2024 total exactly, $100,299.43). The aggregates count each donation once at its ultimate recipient and are the better headline. Note the older repo's own two summaries disagree with each other: its by-recipient file uses the memo-X-excluded total ($14.28M) while its by-contributor file uses the raw total ($16.40M).
- Companies cannot contribute directly to federal candidates. What this captures is (a) individual contributions by people who list the company as their employer, and (b) any company-affiliated PAC's own activity.
- The bare `contributor_employer` Schedule A query times out on the API side, so the script goes via the `by_employer` aggregate, then per-committee Schedule A pulls.
- One earlier bug is worth recording: the first version of `fetch_fec.py` deduplicated the by-employer aggregates on (committee, employer) without the cycle, silently dropping later cycles for committees that appeared in an earlier cycle. That is fixed (the key now includes the cycle), and the aggregates in `data/by_employer.json` were re-fetched live.

## Source

Federal Election Commission, OpenFEC API (https://api.open.fec.gov/v1). Cycles covered: 2022, 2024, 2026. Data pulled November 28–29, 2026.
