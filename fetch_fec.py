#!/usr/bin/env python3
"""Pull FEC itemized contributions linked to OpenAI and Anthropic.

Sources: OpenFEC API (api.open.fec.gov).
- Schedule A (individual contributions) filtered by contributor employer,
  reached via the fast by_employer aggregate, then per-committee Schedule A
  pulls (the bare contributor_employer query times out on the API side).
- Committee records for the firms' own PACs, and Schedule B (disbursements)
  for any company PAC found.

Uses the public DEMO_KEY unless FEC_API_KEY is set in the environment.
Outputs JSON under data/ next to this script, plus data/summary.json.

Methodology notes (also published on the site):
- Employer strings are self-reported by donors, so variants exist
  ("OPENAI", "OPENAI OPCO LLC", "ANTHROPIC PBC", ...). The API's employer
  match catches variants; rows are deduplicated by FEC sub_id.
- Companies cannot contribute directly to federal candidates; what this
  captures is (a) individual contributions by people who list the company
  as their employer, and (b) any company-affiliated PAC's own activity.
- Cycles covered: 2022, 2024, 2026 (2023-present giving).
"""
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict

API_KEY = os.environ.get("FEC_API_KEY", "DEMO_KEY")
BASE = "https://api.open.fec.gov/v1"
HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data")
os.makedirs(OUT, exist_ok=True)
CACHE = os.path.join(OUT, "cache")
os.makedirs(CACHE, exist_ok=True)

COMPANIES = {
    "openai": ["OpenAI"],
    "anthropic": ["Anthropic"],
}
CYCLES = [2022, 2024, 2026]
PER_PAGE = 100
SLEEP_BETWEEN = 0.15  # be polite to the public demo key


def log(*a):
    print(*a, file=sys.stderr, flush=True)


def get(path, params, retries=6):
    """GET an OpenFEC endpoint with retries on 429/5xx."""
    params = dict(params)
    params["api_key"] = API_KEY
    url = BASE + path + "?" + urllib.parse.urlencode(params)
    for attempt in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "fec-ai-contributions/1.0"})
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            body = e.read()[:300].decode("utf-8", "replace")
            if e.code == 429:
                wait = int(e.headers.get("Retry-After", "60"))
                log(f"  429 rate limit, waiting {wait}s (attempt {attempt+1})")
                time.sleep(wait)
                continue
            if e.code in (500, 502, 503, 504):
                wait = 10 * (attempt + 1)
                log(f"  {e.code} {body[:80]} — retry in {wait}s (attempt {attempt+1})")
                time.sleep(wait)
                continue
            raise
        except Exception as e:  # timeouts etc.
            wait = 10 * (attempt + 1)
            log(f"  error {e} — retry in {wait}s (attempt {attempt+1})")
            time.sleep(wait)
    raise RuntimeError(f"GET failed after {retries} attempts: {url}")


def by_employer(company_term, cycle):
    """Aggregate Schedule A totals by committee for one employer term."""
    rows = []
    page = 1
    while True:
        d = get("/schedules/schedule_a/by_employer/",
                {"employer": company_term, "cycle": cycle,
                 "per_page": PER_PAGE, "page": page})
        rows.extend(d["results"])
        if page >= d["pagination"]["pages"]:
            break
        page += 1
        time.sleep(SLEEP_BETWEEN)
    return rows


def schedule_a_for_committee(committee_id, employer_term, cycle):
    """All Schedule A rows for one committee from donors listing the employer."""
    rows = []
    params = {"committee_id": committee_id,
              "contributor_employer": employer_term,
              "two_year_transaction_period": cycle,
              "per_page": PER_PAGE}
    while True:
        d = get("/schedules/schedule_a/", params)
        rows.extend(d["results"])
        li = d["pagination"].get("last_indexes") or {}
        if not li or "last_index" not in li:
            break
        params["last_index"] = li["last_index"]
        if "last_contribution_receipt_date" in li:
            params["last_contribution_receipt_date"] = li["last_contribution_receipt_date"]
        time.sleep(SLEEP_BETWEEN)
    return rows


def committee_record(committee_id):
    d = get(f"/committee/{committee_id}/", {"per_page": 1})
    return d["results"][0] if d["results"] else None


def candidate_record(candidate_id):
    d = get(f"/candidate/{candidate_id}/", {"per_page": 1})
    return d["results"][0] if d["results"] else None


def schedule_b_for_committee(committee_id, cycle):
    rows = []
    params = {"committee_id": committee_id,
              "two_year_transaction_period": cycle, "per_page": PER_PAGE}
    while True:
        d = get("/schedules/schedule_b/", params)
        rows.extend(d["results"])
        li = d["pagination"].get("last_indexes") or {}
        if not li or "last_index" not in li:
            break
        params["last_index"] = li["last_index"]
        if "last_disbursement_date" in li:
            params["last_disbursement_date"] = li["last_disbursement_date"]
        time.sleep(SLEEP_BETWEEN)
    return rows


def committee_totals(committee_id, cycle):
    d = get(f"/committee/{committee_id}/totals/",
            {"cycle": cycle, "per_page": 1})
    return d["results"][0] if d["results"] else None


def main():
    all_rows = {"openai": [], "anthropic": []}
    seen_sub = {"openai": set(), "anthropic": set()}
    aggregates = {"openai": [], "anthropic": []}
    committees_seen = {}
    failed = []  # (slug, cycle, term, cid) pulls that errored; retried at end

    for slug, terms in COMPANIES.items():
        for cycle in CYCLES:
            for term in terms:
                log(f"[{slug} {cycle}] by_employer term={term!r}")
                agg = by_employer(term, cycle)
                log(f"  -> {len(agg)} committee rows")
                for r in agg:
                    # NOTE: the key must include the cycle. An earlier version
                    # keyed on (committee_id, employer) only, which silently
                    # dropped later cycles for committees that also appeared
                    # in an earlier cycle.
                    key = (r["committee_id"], r["employer"], r["cycle"])
                    if key not in {(a["committee_id"], a["employer"], a["cycle"])
                                   for a in aggregates[slug]}:
                        aggregates[slug].append(r)
                # per-committee detail pulls (cached to disk as fetched;
                # a failed pull is recorded and retried at the end, never fatal)
                cids = sorted({r["committee_id"] for r in agg})
                for i, cid in enumerate(cids):
                    cache_file = os.path.join(CACHE, f"{slug}_{cycle}_{cid}.json")
                    if os.path.exists(cache_file):
                        with open(cache_file) as f:
                            rows = json.load(f)
                        log(f"  [{slug} {cycle}] committee {cid} ({i+1}/{len(cids)}) cached ({len(rows)} rows)")
                    else:
                        log(f"  [{slug} {cycle}] committee {cid} ({i+1}/{len(cids)})")
                        try:
                            rows = schedule_a_for_committee(cid, term, cycle)
                        except Exception as e:
                            log(f"  FAILED {cid}: {e} — will retry at end")
                            failed.append((slug, cycle, term, cid))
                            continue
                        with open(cache_file, "w") as f:
                            json.dump(rows, f)
                        time.sleep(SLEEP_BETWEEN)
                    for row in rows:
                        sub = row.get("sub_id")
                        if sub and sub in seen_sub[slug]:
                            continue
                        if sub:
                            seen_sub[slug].add(sub)
                        all_rows[slug].append(row)
                        c = row.get("committee") or {}
                        if c.get("committee_id"):
                            committees_seen[c["committee_id"]] = c

    # Retry any committees that failed, once each
    still_failed = []
    if failed:
        log(f"Retrying {len(failed)} failed committee pulls ...")
        for slug, cycle, term, cid in failed:
            cache_file = os.path.join(CACHE, f"{slug}_{cycle}_{cid}.json")
            try:
                rows = schedule_a_for_committee(cid, term, cycle)
            except Exception as e:
                log(f"  FAILED again {cid}: {e} — skipping (aggregates still cover its totals)")
                still_failed.append((slug, cycle, term, cid))
                continue
            with open(cache_file, "w") as f:
                json.dump(rows, f)
            for row in rows:
                sub = row.get("sub_id")
                if sub and sub in seen_sub[slug]:
                    continue
                if sub:
                    seen_sub[slug].add(sub)
                all_rows[slug].append(row)
                c = row.get("committee") or {}
                if c.get("committee_id"):
                    committees_seen[c["committee_id"]] = c
            time.sleep(SLEEP_BETWEEN)
        if still_failed:
            log(f"  {len(still_failed)} committees still missing from itemized data: "
                f"{[c for _, _, _, c in still_failed]}")

    # Committee details for every committee touched (name/type/party/designation)
    log("Fetching committee details ...")
    committee_details = {}
    for cid in sorted(committees_seen):
        try:
            rec = committee_record(cid)
            if rec:
                committee_details[cid] = rec
        except Exception as e:
            log(f"  committee {cid} failed: {e}")
        time.sleep(SLEEP_BETWEEN)

    # Candidate party for candidate committees
    log("Fetching candidate details ...")
    cand_ids = sorted({r.get("candidate_id") for rows in all_rows.values()
                       for r in rows if r.get("candidate_id")})
    candidates = {}
    for cid in cand_ids:
        try:
            rec = candidate_record(cid)
            if rec:
                candidates[cid] = rec
        except Exception as e:
            log(f"  candidate {cid} failed: {e}")
        time.sleep(SLEEP_BETWEEN)

    # Company-affiliated PACs: search committees by name, and scan pulled data
    pacs = {}
    for q in ("Anthropic", "OpenAI", "Open AI"):
        d = get("/committees/", {"q": q, "per_page": 20})
        for rec in d["results"]:
            name = (rec.get("name") or "") + " " + (rec.get("affiliated_committee_name") or "")
            if "ANTHROPIC" in name.upper() or "OPENAI" in name.upper() or "OPEN AI" in name.upper():
                pacs[rec["committee_id"]] = rec
        time.sleep(SLEEP_BETWEEN)
    for cid, c in committees_seen.items():
        blob = ((c.get("name") or "") + " " + (c.get("affiliated_committee_name") or "")).upper()
        if "ANTHROPIC" in blob or "OPENAI" in blob or "OPEN AI" in blob:
            if cid not in pacs:
                pacs[cid] = committee_details.get(cid, c)

    # Schedule B (disbursements) + totals for each affiliated PAC
    pac_activity = {}
    for cid, rec in pacs.items():
        log(f"PAC {cid} {rec.get('name')}: Schedule B + totals")
        entry = {"committee": rec, "disbursements": {}, "totals": {}}
        for cycle in CYCLES:
            try:
                entry["disbursements"][str(cycle)] = schedule_b_for_committee(cid, cycle)
            except Exception as e:
                log(f"  schedule B {cid} {cycle} failed: {e}")
            try:
                t = committee_totals(cid, cycle)
                if t:
                    entry["totals"][str(cycle)] = t
            except Exception as e:
                log(f"  totals {cid} {cycle} failed: {e}")
            time.sleep(SLEEP_BETWEEN)
        pac_activity[cid] = entry

    # ---- write raw data ----
    for slug in COMPANIES:
        with open(os.path.join(OUT, f"{slug}_contributions.json"), "w") as f:
            json.dump(all_rows[slug], f, indent=1)
        with open(os.path.join(OUT, f"{slug}_by_employer.json"), "w") as f:
            json.dump(aggregates[slug], f, indent=1)
    with open(os.path.join(OUT, "committees.json"), "w") as f:
        json.dump(committee_details, f, indent=1)
    with open(os.path.join(OUT, "candidates.json"), "w") as f:
        json.dump(candidates, f, indent=1)
    with open(os.path.join(OUT, "affiliated_pacs.json"), "w") as f:
        json.dump(pac_activity, f, indent=1)

    # ---- summary ----
    def summarize(slug):
        rows = all_rows[slug]
        by_cycle = defaultdict(lambda: {"total": 0.0, "count": 0})
        by_type = defaultdict(lambda: {"total": 0.0, "count": 0})
        by_party = defaultdict(lambda: {"total": 0.0, "count": 0})
        by_recipient = defaultdict(lambda: {"total": 0.0, "count": 0, "name": "", "type": "", "party": ""})
        by_office = defaultdict(lambda: {"total": 0.0, "count": 0})
        for r in rows:
            amt = float(r.get("contribution_receipt_amount") or 0)
            cyc = r.get("two_year_transaction_period")
            by_cycle[cyc]["total"] += amt
            by_cycle[cyc]["count"] += 1
            c = r.get("committee") or {}
            ctype = c.get("committee_type_full") or c.get("committee_type") or "Unknown"
            by_type[ctype]["total"] += amt
            by_type[ctype]["count"] += 1
            cid = r.get("committee_id")
            rec = by_recipient[cid]
            rec["total"] += amt
            rec["count"] += 1
            rec["name"] = (c.get("name") or r.get("committee_name") or cid)
            rec["type"] = ctype
            cand = candidates.get(r.get("candidate_id") or "")
            party = None
            if cand:
                party = cand.get("party_full") or cand.get("party")
            if not party:
                det = committee_details.get(cid) or {}
                party = det.get("party_full") or det.get("party")
            if not party:
                party = "Unknown / nonpartisan"
            rec["party"] = party
            by_party[party]["total"] += amt
            by_party[party]["count"] += 1
            office = r.get("candidate_office_full") or r.get("candidate_office") or "Non-candidate committee"
            by_office[office]["total"] += amt
            by_office[office]["count"] += 1
        total = sum(v["total"] for v in by_cycle.values())
        count = sum(v["count"] for v in by_cycle.values())
        top = sorted(by_recipient.items(), key=lambda kv: -kv[1]["total"])[:20]
        return {
            "total": round(total, 2), "count": count,
            "by_cycle": {str(k): {"total": round(v["total"], 2), "count": v["count"]}
                         for k, v in sorted(by_cycle.items())},
            "by_committee_type": {k: {"total": round(v["total"], 2), "count": v["count"]}
                                  for k, v in sorted(by_type.items(), key=lambda kv: -kv[1]["total"])},
            "by_party": {k: {"total": round(v["total"], 2), "count": v["count"]}
                         for k, v in sorted(by_party.items(), key=lambda kv: -kv[1]["total"])},
            "by_office": {k: {"total": round(v["total"], 2), "count": v["count"]}
                          for k, v in sorted(by_office.items(), key=lambda kv: -kv[1]["total"])},
            "top_recipients": [{"committee_id": cid, **v, "total": round(v["total"], 2)}
                               for cid, v in top],
        }

    summary = {
        "generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": "Federal Election Commission, OpenFEC API (api.open.fec.gov)",
        "cycles": CYCLES,
        "committees_missing_itemized": [cid for _, _, _, cid in still_failed],
        "openai": summarize("openai"),
        "anthropic": summarize("anthropic"),
        "affiliated_pacs": {cid: {"name": e["committee"].get("name"),
                                  "committee_id": cid,
                                  "committee_type_full": e["committee"].get("committee_type_full"),
                                  "cycles": e["committee"].get("cycles")}
                            for cid, e in pac_activity.items()},
    }
    with open(os.path.join(OUT, "summary.json"), "w") as f:
        json.dump(summary, f, indent=1)
    log("Done.")
    log(json.dumps({k: {"total": v["total"], "count": v["count"]}
                    for k, v in summary.items() if isinstance(v, dict) and "total" in v}, indent=1))


if __name__ == "__main__":
    main()
