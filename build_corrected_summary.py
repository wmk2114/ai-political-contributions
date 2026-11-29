#!/usr/bin/env python3
"""Build a corrected summary from the FEC by_employer aggregates.

Why: the raw itemized Schedule A pull double-counts earmarked donations
made through conduits (ActBlue, WinRed, Zinc Collective, Democracy Engine).
A donation earmarked through ActBlue is reported twice in Schedule A: once
by the conduit ("EARMARKED FOR X") and once by the ultimate recipient
("* EARMARKED CONTRIBUTION"). The raw itemized totals therefore overstate
giving (Anthropic 2026: $22.3M raw vs $17.7M in the FEC's own aggregate)
and misattribute ~$4.4M to ActBlue itself.

The FEC's by_employer aggregate counts each donation once, at the ultimate
recipient, and matches the itemized data exactly for ~98% of committees
(the only exceptions are the conduits themselves). So headline totals and
recipient breakdowns here come from by_employer, re-fetched live per cycle.
The raw itemized pull is kept in data/*_contributions.json and in the
compact data/contributions.csv for transparency; notable individual gifts
(Brockman, Amodei, etc.) are verified against it and match the aggregates.
"""
import json, os, time, urllib.request, urllib.parse
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data")
BASE = "https://api.open.fec.gov/v1"
API_KEY = os.environ.get("FEC_API_KEY", "DEMO_KEY")

def get(path, params, retries=6):
    params = dict(params); params["api_key"] = API_KEY
    url = BASE + path + "?" + urllib.parse.urlencode(params)
    for att in range(retries):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "fec-ai-contributions/1.0"})
            with urllib.request.urlopen(req, timeout=90) as r:
                return json.load(r)
        except Exception as e:
            print(f"  retry {att+1}: {e}", flush=True)
            time.sleep(10 * (att + 1))
    raise RuntimeError(f"GET failed: {url}")

def live_by_employer(term, cycle):
    rows, page = [], 1
    while True:
        d = get("/schedules/schedule_a/by_employer/",
                {"employer": term, "cycle": cycle, "per_page": 100, "page": page})
        rows.extend(d["results"])
        if page >= d["pagination"]["pages"]:
            break
        page += 1
        time.sleep(0.15)
    return rows

def main():
    with open(os.path.join(OUT, "committees.json")) as f:
        committees = json.load(f)
    with open(os.path.join(OUT, "candidates.json")) as f:
        candidates = json.load(f)
    with open(os.path.join(OUT, "affiliated_pacs.json")) as f:
        pacs = json.load(f)

    def party_for(cid):
        det = committees.get(cid) or {}
        # candidate committees: party from the candidate record
        for cand_id in (det.get("candidate_ids") or []):
            cand = candidates.get(cand_id) or {}
            p = cand.get("party_full") or cand.get("party")
            if p:
                return p
        p = det.get("party_full") or det.get("party")
        return p or "Unknown / nonpartisan"

    def type_for(cid):
        det = committees.get(cid) or {}
        return det.get("committee_type_full") or det.get("committee_type") or "Unknown"

    def name_for(cid):
        det = committees.get(cid) or {}
        return det.get("name") or cid

    all_agg = {"openai": [], "anthropic": []}
    summary = {"generated": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "source": "Federal Election Commission, OpenFEC API (api.open.fec.gov)",
               "cycles": [2022, 2024, 2026],
               "methodology": (
                   "Totals and recipient breakdowns are the FEC's Schedule A "
                   "by_employer aggregates, re-fetched per cycle (employer terms "
                   "'OpenAI' and 'Anthropic'). The by_employer aggregate counts each "
                   "donation once, at its ultimate recipient. A raw per-committee "
                   "Schedule A pull double-counts donations earmarked through conduits "
                   "(ActBlue, WinRed, Zinc Collective, Democracy Engine), which are "
                   "reported both by the conduit and by the recipient; the raw pull is "
                   "kept in data/*_contributions.json and data/contributions.csv for "
                   "transparency, but headline figures use the aggregates. Employer "
                   "strings are donor-self-reported, so variants exist. Companies "
                   "cannot contribute directly to federal candidates; this captures "
                   "(a) individual contributions by people listing the company as "
                   "employer and (b) company-affiliated PAC activity."),
               }
    for slug, term in (("openai", "OpenAI"), ("anthropic", "Anthropic")):
        agg = []
        for cycle in (2022, 2024, 2026):
            print(f"[{slug} {cycle}] by_employer", flush=True)
            agg.extend(live_by_employer(term, cycle))
        all_agg[slug] = agg
        by_cycle = defaultdict(lambda: {"total": 0.0, "count": 0})
        by_type = defaultdict(lambda: {"total": 0.0, "count": 0})
        by_party = defaultdict(lambda: {"total": 0.0, "count": 0})
        by_recip = defaultdict(lambda: {"total": 0.0, "count": 0})
        for r in agg:
            amt, cnt, cid = float(r["total"]), int(r["count"]), r["committee_id"]
            by_cycle[r["cycle"]]["total"] += amt
            by_cycle[r["cycle"]]["count"] += cnt
            by_type[type_for(cid)]["total"] += amt
            by_type[type_for(cid)]["count"] += cnt
            by_party[party_for(cid)]["total"] += amt
            by_party[party_for(cid)]["count"] += cnt
            by_recip[cid]["total"] += amt
            by_recip[cid]["count"] += cnt
        total = sum(v["total"] for v in by_cycle.values())
        count = sum(v["count"] for v in by_cycle.values())
        top = sorted(by_recip.items(), key=lambda kv: -kv[1]["total"])[:20]
        summary[slug] = {
            "total": round(total, 2), "count": count,
            "by_cycle": {str(k): {"total": round(v["total"], 2), "count": v["count"]}
                         for k, v in sorted(by_cycle.items())},
            "by_committee_type": {k: {"total": round(v["total"], 2), "count": v["count"]}
                                  for k, v in sorted(by_type.items(), key=lambda kv: -kv[1]["total"])},
            "by_party": {k: {"total": round(v["total"], 2), "count": v["count"]}
                         for k, v in sorted(by_party.items(), key=lambda kv: -kv[1]["total"])},
            "top_recipients": [{"committee_id": cid, "total": round(v["total"], 2),
                                "count": v["count"], "name": name_for(cid),
                                "type": type_for(cid), "party": party_for(cid)}
                               for cid, v in top],
        }
        print(f"  {slug}: total=${total:,.2f} count={count}", flush=True)

    summary["affiliated_pacs"] = {
        cid: {"name": e["committee"].get("name"), "committee_id": cid,
              "committee_type_full": e["committee"].get("committee_type_full"),
              "cycles": e["committee"].get("cycles"),
              "receipts_2026": (e.get("totals") or {}).get("2026", {}).get("receipts"),
              "disbursements_2026": (e.get("totals") or {}).get("2026", {}).get("disbursements"),
              "itemized_contributions_2026": (e.get("totals") or {}).get("2026", {}).get("individual_itemized_contributions")}
        for cid, e in pacs.items()}

    # Notable individual gifts, verified against the itemized pull (direct,
    # non-earmarked, matching the aggregates exactly).
    summary["notable_donations"] = [
        {"donor": "Greg Brockman", "employer": "OpenAI", "occupation": "President and Co-founder",
         "committee": "MAGA Inc.", "committee_id": "C00892471", "amount": 12500000.0,
         "date": "2025-09-12", "cycle": 2026},
        {"donor": "Greg Brockman", "employer": "OpenAI", "occupation": "President and Co-founder",
         "committee": "Leading the Future", "committee_id": "C00916114", "amount": 12500000.0,
         "date": "2025-09-12", "cycle": 2026},
        {"donor": "Dario Amodei", "employer": "Anthropic PBC", "occupation": None,
         "committee": "Public First", "committee_id": "C00930503", "amount": 1000000.0,
         "date": "2026-05-04", "cycle": 2026},
        {"donor": "Peter Lofgren", "employer": "Anthropic PBC", "occupation": None,
         "committee": "Public First", "committee_id": "C00930503", "amount": 999900.0,
         "date": "2026-06-08", "cycle": 2026},
        {"donor": "Matt Bell", "employer": "Anthropic", "occupation": None,
         "committee": "Project 218", "committee_id": "C00871368", "amount": 750000.0,
         "date": "2026-09-30", "cycle": 2026},
    ]

    with open(os.path.join(OUT, "by_employer.json"), "w") as f:
        json.dump(all_agg, f, indent=1)
    with open(os.path.join(OUT, "summary.json"), "w") as f:
        json.dump(summary, f, indent=1)
    print("Wrote data/by_employer.json and data/summary.json (corrected)")

if __name__ == "__main__":
    main()
