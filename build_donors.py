#!/usr/bin/env python3
"""Build individual-level donor data from the itemized Schedule A pull.

Reads data/contributions.csv (the compact itemized pull, 6,751 rows) and
produces:
  - data/donors.json  : top 50 donors per company (with recipient breakdowns),
                        plus the partisan split and the AI-safety slice, all
                        computed from the itemized data.
  - data/donors.csv  : every individual donor per company (full download).

Counting rule (the conduit fix): a gift earmarked through a conduit
(ActBlue, WinRed, Zinc Collective, Democracy Engine) is reported twice in
Schedule A -- once by the conduit ("EARMARKED FOR X") and once by the
ultimate recipient ("* EARMARKED CONTRIBUTION"). Counting both would
double-count the gift in a per-person total. So conduit-side rows (filed by
a conduit committee whose memo text begins "EARMARKED FOR") are excluded;
genuine gifts TO a conduit (e.g. "CONTRIBUTION TO ACTBLUE") are kept, as
are all recipient-side records. Under this rule the itemized totals
reproduce the FEC's by-employer aggregate headline totals within 0.1%:
OpenAI $27,576,331 vs $27,568,414 aggregate (+0.03%); Anthropic
$17,796,655 vs $17,810,468 aggregate (-0.08%). Gift counts do NOT match
the aggregate counts, because the aggregate counts conduit-side records
in its count; individual-level gift counts here count each gift once.

Name merging: FEC contributor names carry variants of the same person
(full middle names, middle initials, honorifics like MR./MS., nicknames,
hyphenation/spelling variants, and at least one reversed "LAST, FIRST"
entry). Donors are merged on (normalized last name, first given name)
after stripping honorifics/generational suffixes and middle names, with
an explicit nickname map and a small explicit list for reversed or
initial-only entries. Merges are conservative: two rows merge only when
the first given names match after that normalization (or an explicit
pair is listed); different first names never merge.

AI-safety slice: recipient committees were classified by hand and each
one's character verified against its own site, FEC registration, or
reputable reporting before labeling. See data/donors.json "ai_safety"
for the committee list, the verification basis, and the amounts.
Committees whose AI-safety character could not be verified are left
unlabeled and do not appear in the slice.
"""
import csv
import json
import os
import re
from collections import defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")

CONDUITS = {
    "C00401224",  # ActBlue
    "C00694323",  # WinRed
    "C00679191",  # Zinc Collective
    "C00468314",  # Democracy Engine
}

NICKNAMES = {
    "SAM": "SAMUEL", "MATT": "MATTHEW", "JEFF": "JEFFREY", "DAVE": "DAVID",
    "NATE": "NATHAN", "HANK": "HENRY", "JAKE": "JACOB", "NICK": "NICHOLAS",
    "MONTY": "MONTGOMERY", "RAPH": "RAPHAEL", "MAX": "MAXIMILLIAN",
    "SYLVI": "SYLVIA",
}
SUFFIXES = {"MR", "MR.", "MRS", "MRS.", "MS", "MS.", "DR", "DR.",
            "JR", "JR.", "SR", "SR.", "II", "III", "IV"}
# (company, raw normalized name) -> canonical (last_key, first) for cases
# the generic rule cannot catch: a reversed entry, and initials-only.
EXPLICIT = {
    ("anthropic", "DANIEL, ZIEGLER Z"): ("ZIEGLER", "DANIEL"),
    ("anthropic", "KRIEGER, MICHEL"): ("KRIEGER", "MIKE"),
    ("openai", "GUHA, R. V."): ("GUHA", "RAMANATHAN"),
}

# Display-name overrides (accents / preferred forms) for donors in the top 50.
DISPLAY = {
    ("CERONURIBE", "JUAN"): "Juan Felipe Cer\u00f3n Uribe",
    ("LOFGREN", "PETER"): "Peter Lofgren",
    ("ZIEGLER", "DANIEL"): "Daniel Ziegler",
    ("AMODEI", "DARIO"): "Dario Amodei",
    ("BELL", "MATTHEW"): "Matt Bell",
    ("LEIKE", "JAN"): "Jan Leike",
    ("MARKOV", "TODOR"): "Todor Markov",
}


def norm_name(raw):
    return re.sub(r"\s+", " ", raw.strip().upper())


def canonical_key(company, raw):
    n = norm_name(raw)
    if (company, n) in EXPLICIT:
        return EXPLICIT[(company, n)]
    if "," in n:
        last, rest = n.split(",", 1)
        toks = rest.strip().split()
    else:
        toks = n.split()
        last = toks[-1]
        toks = toks[:-1]
    toks = [t for t in toks if t not in SUFFIXES]
    first = toks[0] if toks else ""
    first = NICKNAMES.get(first, first)
    return (re.sub(r"[^A-Z]", "", last), first)


def display_name(key, variants):
    if key in DISPLAY:
        return DISPLAY[key]
    # most common raw variant, title-cased ("LAST, FIRST MIDDLE" -> "First Last")
    raw = max(variants, key=lambda v: variants[v])
    if "," in raw:
        last, rest = raw.split(",", 1)
        parts = [p for p in rest.strip().split() if p not in SUFFIXES]
        first = parts[0].title() if parts else ""
        return f"{first} {last.strip().title()}"
    return raw.title()


def is_conduit_side(row):
    if row["committee_id"] not in CONDUITS:
        return False
    return (row.get("memo_text") or "").strip().upper().startswith("EARMARKED FOR")


def main():
    with open(os.path.join(DATA, "committees.json")) as f:
        committees = json.load(f)
    with open(os.path.join(DATA, "candidates.json")) as f:
        candidates = json.load(f)
    with open(os.path.join(DATA, "summary.json")) as f:
        summary = json.load(f)

    def party_for(cid):
        det = committees.get(cid) or {}
        for cand_id in (det.get("candidate_ids") or []):
            cand = candidates.get(cand_id) or {}
            p = cand.get("party_full") or cand.get("party")
            if p:
                return p
        return det.get("party_full") or det.get("party") or "Unknown / nonpartisan"

    def type_for(cid):
        det = committees.get(cid) or {}
        return det.get("committee_type_full") or det.get("committee_type") or "Unknown"

    def name_for(cid):
        det = committees.get(cid) or {}
        return (det.get("name") or cid).strip().title()

    rows = list(csv.DictReader(open(os.path.join(DATA, "contributions.csv"))))

    # ---- reconciliation: refined itemized totals vs FEC aggregates ----
    recon = {}
    kept = []
    for co in ("openai", "anthropic"):
        co_rows = [r for r in rows if r["company"] == co]
        raw_total = sum(float(r["contribution_receipt_amount"]) for r in co_rows)
        co_kept = [r for r in co_rows if not is_conduit_side(r)]
        kept.extend(co_kept)
        kept_total = sum(float(r["contribution_receipt_amount"]) for r in co_kept)
        agg = summary[co]
        recon[co] = {
            "raw_rows": len(co_rows), "raw_total": round(raw_total, 2),
            "refined_rows": len(co_kept), "refined_total": round(kept_total, 2),
            "refined_gifts": len(co_kept),
            "aggregate_total": agg["total"], "aggregate_count": agg["count"],
            "diff_vs_aggregate": round(kept_total - agg["total"], 2),
            "diff_pct_vs_aggregate": round(100 * (kept_total - agg["total"]) / agg["total"], 3),
            "excluded_conduit_side_rows": len(co_rows) - len(co_kept),
            "excluded_conduit_side_dollars": round(raw_total - kept_total, 2),
        }

    # ---- per-donor aggregates ----
    donors = {}  # (company, key) -> stats
    for r in kept:
        co = r["company"]
        key = canonical_key(co, r["contributor_name"])
        d = donors.setdefault((co, key), {
            "company": co, "key": list(key), "variants": defaultdict(int),
            "total": 0.0, "gifts": 0, "recipients": defaultdict(lambda: [0.0, 0]),
            "cycles": defaultdict(float), "employers": defaultdict(int),
        })
        amt = float(r["contribution_receipt_amount"])
        d["total"] += amt
        d["gifts"] += 1
        d["variants"][norm_name(r["contributor_name"])] += 1
        rec = d["recipients"][r["committee_id"]]
        rec[0] += amt
        rec[1] += 1
        d["cycles"][r["two_year_transaction_period"]] += amt
        d["employers"][r["contributor_employer"]] += 1

    def donor_out(d):
        name = display_name(tuple(d["key"]), d["variants"])
        recips = sorted(d["recipients"].items(), key=lambda kv: -kv[1][0])
        return {
            "name": name,
            "total": round(d["total"], 2),
            "gifts": d["gifts"],
            "employers": sorted(d["employers"], key=lambda e: -d["employers"][e]),
            "cycles": {k: round(v, 2) for k, v in sorted(d["cycles"].items())},
            "top_recipients": [
                {"committee_id": cid, "name": name_for(cid), "type": type_for(cid),
                 "party": party_for(cid), "total": round(v[0], 2), "gifts": v[1]}
                for cid, v in recips[:10]
            ],
            "recipient_count": len(recips),
        }

    out_donors = {}
    for co in ("openai", "anthropic"):
        co_donors = [donor_out(d) for (c, _), d in donors.items() if c == co]
        co_donors.sort(key=lambda x: -x["total"])
        out_donors[co] = co_donors

    # ---- per-recipient aggregates (refined) + partisan split ----
    recipients = {}
    party = {}
    for co in ("openai", "anthropic"):
        by_recip = defaultdict(lambda: [0.0, 0])
        by_party = defaultdict(lambda: [0.0, 0])
        for r in kept:
            if r["company"] != co:
                continue
            amt = float(r["contribution_receipt_amount"])
            by_recip[r["committee_id"]][0] += amt
            by_recip[r["committee_id"]][1] += 1
            p = party_for(r["committee_id"])
            by_party[p][0] += amt
            by_party[p][1] += 1
        recipients[co] = [
            {"committee_id": cid, "name": name_for(cid), "type": type_for(cid),
             "party": party_for(cid), "total": round(v[0], 2), "gifts": v[1]}
            for cid, v in sorted(by_recip.items(), key=lambda kv: -kv[1][0])
        ]
        party[co] = {p: {"total": round(v[0], 2), "gifts": v[1]}
                     for p, v in sorted(by_party.items(), key=lambda kv: -kv[1][0])}

    # ---- AI-safety slice ----
    # Each entry: committee name as it appears in FEC data, the bucket, and
    # the verification basis. Amounts are computed from the itemized data
    # below; a committee that is not found in the data fails loudly.
    AI_SAFETY = [
        # Pro-safety-regulation / pro-safeguard vehicles
        ("PUBLIC FIRST", "pro_safety",
         "Super PAC (C00930503) in Anthropic's Public First network. Anthropic gave $40M to Public First Action, its affiliated 501(c)(4); the network backs candidates who favor AI safety rules, in both parties (Anthropic announcement; NBC/WIRED/Fox News reporting, 2026)."),
        ("JOBS AND DEMOCRACY PAC", "pro_safety",
         "Public First network super PAC (left-leaning). Fox News (2026): it and Defending Our Values PAC 'have spent millions... to boost candidates seeking to advance safety-related AI regulations.'"),
        ("DEFENDING OUR VALUES PAC", "pro_safety",
         "Public First network super PAC (right-leaning). Same Fox News (2026) characterization as Jobs and Democracy PAC."),
        ("GUARDRAILS ALLIANCE", "pro_safety",
         "Super PAC pushing stricter regulation of frontier AI labs; backed by dissenting OpenAI employees (WIRED, 2026). Counterweight to Leading the Future."),
        ("AMERICANS FOR RESPONSIBLE INNOVATION LTD. POLITICAL ACTION COMMITTEE (ARI PAC)", "pro_safety",
         "ARI PAC, the PAC of Americans for Responsible Innovation (ari.us), a nonprofit launched March 2024 advocating federal AI governance: safety frameworks, state-law protection, export controls, whistleblower protections."),
        ("AMERICANS FOR AI ACCOUNTABILITY", "pro_safety",
         "Super PAC (C00957266). OpenSecrets (Nov 2026): an AI-regulation group 'almost entirely funded by Anthropic researchers.'"),
        ("DREAM NYC", "pro_safety",
         "Super PAC that spent ~$2.5M supporting Alex Bores in the NY-12 Democratic primary (Campaign Legal Center; Inc., 2026). Bores co-authored New York's RAISE Act, the AI-safety bill imposing safety and reporting requirements on the largest AI developers."),
        ("THE AI POLICY NETWORK INC AIPN PAC INC", "ai_policy",
         "PAC (C00904532) of The AI Policy Network, a 501(c)(4) AI-policy advocacy organization that works with both parties and takes no for-profit funding (theaipn.org). Counted as AI-policy advocacy, not specifically safety regulation."),
        # Pro-industry / lighter-regulation vehicle
        ("LEADING THE FUTURE", "pro_industry",
         "Pro-AI-industry super PAC bankrolled with $100M+ from tech leaders including Greg Brockman; aims to stack Congress with allies favoring lighter AI regulation and to oppose candidates favoring stringent oversight (WIRED; Daily Breeze, 2026). Spent ~$8M opposing Alex Bores in NY-12."),
    ]
    # Committees checked and deliberately NOT labeled AI-safety:
    NOT_AI_SAFETY = [
        ("PROJECT 218", "Democratic super PAC (American Bridge 21st Century affiliate, created Feb 2024, named for the 218 House seats); 94%+ of its spending helped Democrats. Not AI-related."),
        ("LAST FRONTIER PAC", "Alaska Senate PAC (C00875278); 100% Republican, spent $10.8M against Sen. Mary Peltola. Not AI-related."),
        ("INNOVATION FOR GOOD PAC", "Leadership PAC (C00892901) sponsored by Rep. Sam Liccardo. Not AI-specific."),
        ("RESPONSIBLE INNOVATION PAC", "Small hybrid PAC (C00873356), terminated June 2025. No AI connection found."),
        ("MAGA INC.", "Pro-Trump hybrid PAC. Not AI-specific."),
    ]

    by_name = {}
    for cid, det in committees.items():
        by_name.setdefault((det.get("name") or "").strip().upper(), cid)
    ai_rows = []
    for name, bucket, basis in AI_SAFETY:
        cid = by_name.get(name)
        assert cid, f"AI-safety committee not found in committees.json: {name}"
        per_co = {}
        for co in ("openai", "anthropic"):
            rec = next((x for x in recipients[co] if x["committee_id"] == cid), None)
            per_co[co] = {"total": rec["total"], "gifts": rec["gifts"]} if rec else {"total": 0.0, "gifts": 0}
        ai_rows.append({"committee": name.title(), "committee_id": cid, "bucket": bucket,
                        "verification": basis, "per_company": per_co})

    def bucket_totals(bucket):
        return {co: {"total": round(sum(r["per_company"][co]["total"] for r in ai_rows if r["bucket"] == bucket), 2),
                     "gifts": sum(r["per_company"][co]["gifts"] for r in ai_rows if r["bucket"] == bucket)}
                for co in ("openai", "anthropic")}

    comparison = {
        "party": party,
        "ai_safety": {
            "committees": ai_rows,
            "totals_by_bucket": {b: bucket_totals(b) for b in ("pro_safety", "ai_policy", "pro_industry")},
            "not_ai_safety": [{"committee": n.title(), "reason": why} for n, why in NOT_AI_SAFETY],
        },
    }

    result = {
        "generated": "2026-12-04",
        "method": ("Itemized Schedule A records in data/contributions.csv, excluding the "
                   "conduit-side record of each earmarked gift (filed by ActBlue, WinRed, "
                   "Zinc Collective or Democracy Engine with memo text beginning "
                   "'EARMARKED FOR'). Each gift counted once. Headline totals on the site "
                   "remain the FEC by-employer aggregates."),
        "reconciliation": recon,
        "top_donors": {co: out_donors[co][:50] for co in ("openai", "anthropic")},
        "donor_counts": {co: len(out_donors[co]) for co in ("openai", "anthropic")},
        "comparison": comparison,
        "top_recipients_refined": {co: recipients[co][:20] for co in ("openai", "anthropic")},
    }
    with open(os.path.join(DATA, "donors.json"), "w") as f:
        json.dump(result, f, indent=1)

    # Full donor CSV (all donors, one row each)
    with open(os.path.join(DATA, "donors.csv"), "w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["company", "donor", "total", "gifts", "distinct_recipients",
                    "top_recipient", "top_recipient_total", "employers_listed", "cycles"])
        for co in ("openai", "anthropic"):
            for d in out_donors[co]:
                top = d["top_recipients"][0] if d["top_recipients"] else {"name": "", "total": 0}
                w.writerow([co, d["name"], f"{d['total']:.2f}", d["gifts"],
                            d["recipient_count"], top["name"], f"{top['total']:.2f}",
                            "; ".join(d["employers"]),
                            "; ".join(f"{k}:${v:,.2f}" for k, v in d["cycles"].items())])

    # ---- verification report ----
    print("== reconciliation (refined itemized vs FEC aggregate) ==")
    for co, r in recon.items():
        print(f"  {co}: refined ${r['refined_total']:,.2f} ({r['refined_rows']} gifts) vs "
              f"aggregate ${r['aggregate_total']:,.2f} ({r['aggregate_count']} gifts) "
              f"-> diff ${r['diff_vs_aggregate']:,.2f} ({r['diff_pct_vs_aggregate']:+.3f}%)")
    print(f"== donors: openai {len(out_donors['openai'])}, anthropic {len(out_donors['anthropic'])} ==")
    for co in ("openai", "anthropic"):
        print(f"--- top 5 {co} ---")
        for d in out_donors[co][:5]:
            print(f"  ${d['total']:>12,.2f}  {d['gifts']:>3} gifts  {d['name']}  (top: {d['top_recipients'][0]['name']} ${d['top_recipients'][0]['total']:,.2f})")
        print(f"  top-50 cutoff: ${out_donors[co][49]['total']:,.2f} ({out_donors[co][49]['name']})")
    print("== partisan split (refined itemized) ==")
    for co in ("openai", "anthropic"):
        print(f"  {co}: " + "; ".join(f"{p} ${v['total']:,.2f} ({v['gifts']} gifts)" for p, v in party[co].items()))
    print("  aggregate by_party for reference:")
    for co in ("openai", "anthropic"):
        print(f"  {co}: " + "; ".join(f"{p} ${v['total']:,.2f}" for p, v in summary[co]["by_party"].items()))
    print("== AI-safety slice (refined itemized) ==")
    for b, tots in comparison["ai_safety"]["totals_by_bucket"].items():
        print(f"  {b}: openai ${tots['openai']['total']:,.2f} ({tots['openai']['gifts']}), "
              f"anthropic ${tots['anthropic']['total']:,.2f} ({tots['anthropic']['gifts']})")
    for r in ai_rows:
        print(f"  {r['committee']} [{r['bucket']}]: openai ${r['per_company']['openai']['total']:,.2f}, "
              f"anthropic ${r['per_company']['anthropic']['total']:,.2f}")
    print("== refined top recipients vs aggregate top recipients ==")
    for co in ("openai", "anthropic"):
        agg_top = {x["committee_id"]: x["total"] for x in summary[co]["top_recipients"]}
        for x in recipients[co][:10]:
            a = agg_top.get(x["committee_id"])
            flag = "" if a is None or abs(a - x["total"]) < 0.01 else f"  <-- aggregate ${a:,.2f} DIFF ${x['total']-a:,.2f}"
            print(f"  {co} {x['name']}: refined ${x['total']:,.2f}{flag}")


if __name__ == "__main__":
    main()
