#!/usr/bin/env python3
"""Compare our generated XML with a reference XML of the same company and year,
fact by fact — the Compare screen (app/compare.py) from the command line.

    python3 scripts/compare_xml.py ours.xml reference.xml
    python3 scripts/compare_xml.py ours.xml reference.xml --json out.json

Exit code 0 when compared, 2 when refused (different company or year, or a
file that is not an instance for this taxonomy).
"""

import argparse
import json
import os
import sys

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("ours")
    ap.add_argument("reference")
    ap.add_argument("--json", metavar="PATH", help="write the full result here")
    args = ap.parse_args(argv)

    from app.compare import BUCKETS, compare_instances
    from taxonomy_index.query import TaxonomyDB
    result = compare_instances(args.ours, args.reference,
                               TaxonomyDB(os.path.join(REPO, "data", "taxonomy.db")))
    if not result["ok"]:
        print(result["error"], file=sys.stderr)
        return 2
    h = result["headline"]
    print(h["sentence"])
    print(f"\nReference {h['reference_facts']:,} facts · ours {h['our_facts']:,} · "
          f"rounding ours {result['rounding']['ours']}, "
          f"reference {result['rounding']['reference']}")
    for key, value in h.items():
        if key != "sentence":
            print(f"  {key:<28}{value:>7,}")
    print()
    for s in result["sections"]:
        counts = ", ".join(f"{s['counts'][b]} {BUCKETS[b][2]}"
                           for b in BUCKETS if s["counts"].get(b))
        print(f"{s['title']}: {counts}")
    if args.json:
        with open(args.json, "w", encoding="utf-8") as fh:
            json.dump(result, fh, indent=1, ensure_ascii=False)
        print(f"\nFull result: {args.json}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
