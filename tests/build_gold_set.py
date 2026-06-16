"""
Loop B gold-set builder.

The filed element in an MCA-accepted instance IS the right answer. This
extracts, from every XML in data/golden/, the set of taxonomy concepts that
actually appear as FACTS (elements carrying a contextRef), and pairs each
with its taxonomy standard label + structural metadata from taxonomy.db.

That gives ground-truth (standard_label -> element) pairs to score the
matcher against. We additionally derive (real-world variant label ->
element) cases from the firm's legacy patterns, restricted to gold
elements, for a messy-label eval.

Run as a script to (re)write the gold artifact + print a report:
    python -m tests.build_gold_set
"""

import os
import re
import sys
import glob
import json

from lxml import etree

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, REPO_ROOT)

from matcher.normalize import normalize_label  # noqa: E402

GOLDEN_DIR = os.path.join(REPO_ROOT, "data", "golden")
GOLD_ARTIFACT = os.path.join(REPO_ROOT, "data", "gold", "golden_elements.json")
LEGACY_MAPPINGS = os.path.join(
    REPO_ROOT, "legacy", "xbrl_generator", "mappings", "element_mappings.json")

# concept namespaces of the C&I 2016 taxonomy (facts live here)
CONCEPT_NS = {
    "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-gaap",
    "http://www.icai.org/xbrl/taxonomy/2016-03-31/in-ca",
}


def filed_concepts(xml_path: str) -> set:
    """Local names of every fact (element with a contextRef) in the
    concept namespaces. Excludes contexts/units/dimension members."""
    root = etree.parse(xml_path).getroot()
    names = set()
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        if el.get("contextRef") is None:
            continue                      # not a fact
        qn = etree.QName(el)
        if qn.namespace in CONCEPT_NS:
            names.add(qn.localname)
    return names


def build_gold_set(golden_dir: str, db) -> dict:
    """Return {elements: [...], unresolved: [...], files: [...]}.

    Each element entry: name, qname, namespace, standard_label,
    period_type, balance, data_type, is_text_block.
    `unresolved` lists filed concepts absent from taxonomy.db (should be
    empty for a clean golden filing + correct indexer)."""
    files = sorted(glob.glob(os.path.join(golden_dir, "*.xml")))
    filed = set()
    for f in files:
        filed |= filed_concepts(f)

    elements, unresolved = [], []
    for name in sorted(filed):
        e = db.element(name)
        if e is None:
            unresolved.append(name)
            continue
        elements.append({
            "element": e["name"],
            "qname": e["qname"],
            "namespace": e["namespace"],
            "standard_label": _standard_label(db, name),
            "period_type": e["period_type"],
            "balance": e["balance"],
            "data_type": e["data_type"],
            "is_text_block": bool(e["is_text_block"]),
        })
    return {"elements": elements, "unresolved": unresolved,
            "files": [os.path.basename(f) for f in files]}


def variant_cases(db, gold_elements) -> list:
    """(messy real-world label -> element) cases from legacy patterns,
    restricted to elements present in the gold set. Used for the messy-label
    retrieval eval. De-duplicated on (normalized phrase, element)."""
    gold_names = {e["element"] for e in gold_elements}
    if not os.path.exists(LEGACY_MAPPINGS):
        return []
    with open(LEGACY_MAPPINGS, encoding="utf-8") as f:
        raw = json.load(f)
    seen, cases = set(), []
    for m in raw.get("mappings", []):
        el = m.get("element")
        if el not in gold_names or db.element(el) is None:
            continue
        for pat in m.get("patterns", []):
            phrase = normalize_label(pat)
            if not phrase:
                continue
            # skip a variant identical to the element's own standard label
            key = (phrase, el)
            if key in seen:
                continue
            seen.add(key)
            cases.append({"label": pat, "element": el})
    return cases


def _standard_label(db, name: str) -> str:
    for lab in db.labels(name):
        if lab["role"] == "label" and lab["lang"] == "en":
            return lab["label"]
    return ""


def _main():
    from taxonomy_index.query import TaxonomyDB
    db = TaxonomyDB(os.path.join(REPO_ROOT, "data", "taxonomy.db"))
    gold = build_gold_set(GOLDEN_DIR, db)
    os.makedirs(os.path.dirname(GOLD_ARTIFACT), exist_ok=True)
    with open(GOLD_ARTIFACT, "w", encoding="utf-8") as f:
        json.dump(gold, f, indent=2, ensure_ascii=False)
        f.write("\n")
    cases = variant_cases(db, gold["elements"])
    print(f"golden files: {gold['files']}")
    print(f"filed concepts (gold elements): {len(gold['elements'])}")
    print(f"unresolved (filed but absent from taxonomy.db): "
          f"{len(gold['unresolved'])}")
    for u in gold["unresolved"]:
        print(f"   ! {u}")
    print(f"legacy variant cases (restricted to gold elements): {len(cases)}")
    by_ns = {}
    for e in gold["elements"]:
        by_ns[e["namespace"].split("/")[-1]] = by_ns.get(
            e["namespace"].split("/")[-1], 0) + 1
    print(f"by namespace: {by_ns}")
    print(f"wrote {GOLD_ARTIFACT}")


if __name__ == "__main__":
    _main()
