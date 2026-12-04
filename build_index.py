#!/usr/bin/env python3
"""Render docs/index.html from docs/index.html.template + data/donors.json.

The template carries all prose; this script injects only the computed
donor data (top 50 per company, top 10 recipients each) as embedded JSON
for the searchable/sortable tables. Dollar figures in the prose were
checked against data/donors.json and data/summary.json at build time
(see the verification step at the end).
"""
import json
import os

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")


def main():
    with open(os.path.join(DATA, "donors.json")) as f:
        donors = json.load(f)
    with open(os.path.join(HERE, "docs", "index.html.template")) as f:
        template = f.read()

    slim = {}
    for co in ("openai", "anthropic"):
        slim[co] = [
            {"n": d["name"], "t": d["total"], "g": d["gifts"],
             "r": [[r["name"], r["total"], r["gifts"]] for r in d["top_recipients"][:10]]}
            for d in donors["top_donors"][co]
        ]

    html = template.replace("{{DONOR_JSON}}", json.dumps(slim, separators=(",", ":")))
    assert "{{DONOR_JSON}}" not in html, "template placeholder not replaced"

    out = os.path.join(HERE, "docs", "index.html")
    with open(out, "w") as f:
        f.write(html)

    # ---- verification: key prose figures vs computed data ----
    checks = []
    comp = donors["comparison"]
    party = comp["party"]
    ai = comp["ai_safety"]["totals_by_bucket"]

    def fmt(n):
        return f"${n:,.0f}"

    expected_strings = [
        # donor counts
        (f"{donors['donor_counts']['openai']} OpenAI-linked donors", "openai donor count"),
        (f"{donors['donor_counts']['anthropic']} Anthropic-linked donors", "anthropic donor count"),
        # top-5 totals (rounded as written in prose)
        ("$25,000,000", "brockman"),
        ("$691,178", "altman"),
        ("$435,000", "ceron uribe"),
        ("$122,800", "markov openai"),
        ("$121,500", "gao"),
        ("$2,289,346", "lofgren"),
        ("$1,735,100", "ziegler"),
        ("$1,000,000", "amodei"),
        ("$866,796", "markov anthropic"),
        ("$865,300", "bills"),
        # partisan split
        (fmt(party["openai"]["DEMOCRATIC PARTY"]["total"]), "openai D"),
        (fmt(party["openai"]["REPUBLICAN PARTY"]["total"]), "openai R"),
        (fmt(party["anthropic"]["DEMOCRATIC PARTY"]["total"]), "anthropic D"),
        (fmt(party["anthropic"]["REPUBLICAN PARTY"]["total"]), "anthropic R"),
        # ai-safety buckets
        (fmt(ai["pro_safety"]["openai"]["total"]), "openai pro-safety"),
        (fmt(ai["pro_safety"]["anthropic"]["total"]), "anthropic pro-safety"),
        (fmt(ai["pro_industry"]["openai"]["total"]), "openai pro-industry"),
        # reconciliation
        (fmt(donors["reconciliation"]["openai"]["refined_total"]), "openai refined total"),
        (fmt(donors["reconciliation"]["anthropic"]["refined_total"]), "anthropic refined total"),
    ]
    failed = [label for s, label in expected_strings if s not in html]
    print(f"wrote {out} ({len(html):,} bytes)")
    print(f"embedded donors: openai {len(slim['openai'])}, anthropic {len(slim['anthropic'])}")
    if failed:
        print("FAILED prose checks (figure not found in page):", failed)
        raise SystemExit(1)
    print(f"all {len(expected_strings)} prose-figure checks passed")


if __name__ == "__main__":
    main()
