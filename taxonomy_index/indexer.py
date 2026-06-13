"""
XBRL Taxonomy Indexer — Phase 1 of the XBRL CS Tool.

Parses an XBRL taxonomy folder (MCA C&I Taxonomy 2016 / Ind-AS) into a
single SQLite database that powers:
  - the constrained-retrieval matcher (element search)
  - the review screen's constrained dropdowns
  - calculation-linkbase validation (rollup checks)
  - presentation ordering for the human-readable preview
  - dimensional (axis/member) context generation

Usage:
    python indexer.py /path/to/taxonomy/folder taxonomy.db
"""

import os
import re
import sys
import json
import sqlite3
from lxml import etree

# ---------------------------------------------------------------- namespaces
NS = {
    "xsd": "http://www.w3.org/2001/XMLSchema",
    "xlink": "http://www.w3.org/1999/xlink",
    "link": "http://www.xbrl.org/2003/linkbase",
    "xbrli": "http://www.xbrl.org/2003/instance",
    "xbrldt": "http://xbrl.org/2005/xbrldt",
}

SUBST_ITEM = "{http://www.xbrl.org/2003/instance}item"


# ---------------------------------------------------------------- schema
def build_db(db_path: str) -> sqlite3.Connection:
    if os.path.exists(db_path):
        os.remove(db_path)
    con = sqlite3.connect(db_path)
    con.executescript(
        """
        CREATE TABLE elements (
            id INTEGER PRIMARY KEY,
            name TEXT NOT NULL,              -- element local name (the tag)
            qname TEXT NOT NULL,             -- prefix:name as used in instance
            namespace TEXT,
            data_type TEXT,                  -- monetaryItemType, stringItemType...
            period_type TEXT,                -- instant | duration
            balance TEXT,                    -- debit | credit | NULL
            abstract INTEGER DEFAULT 0,
            nillable INTEGER DEFAULT 1,
            substitution_group TEXT,         -- item | dimensionItem | hypercubeItem
            is_text_block INTEGER DEFAULT 0,
            source_file TEXT
        );
        CREATE UNIQUE INDEX idx_el_name ON elements(name);

        CREATE TABLE labels (
            element_name TEXT NOT NULL,
            role TEXT NOT NULL,              -- standard | terse | documentation...
            lang TEXT DEFAULT 'en',
            label TEXT NOT NULL
        );
        CREATE INDEX idx_lab_el ON labels(element_name);

        CREATE TABLE presentation (
            elr TEXT NOT NULL,               -- extended link role (statement/note)
            parent TEXT,
            child TEXT NOT NULL,
            ord REAL,
            preferred_label TEXT
        );
        CREATE INDEX idx_pres_elr ON presentation(elr);
        CREATE INDEX idx_pres_child ON presentation(child);

        CREATE TABLE calculation (
            elr TEXT NOT NULL,
            parent TEXT NOT NULL,
            child TEXT NOT NULL,
            weight REAL NOT NULL,
            ord REAL
        );
        CREATE INDEX idx_calc_parent ON calculation(parent);

        CREATE TABLE dimensions (
            elr TEXT NOT NULL,
            arcrole TEXT NOT NULL,           -- hypercube-dimension, dimension-domain...
            from_el TEXT NOT NULL,
            to_el TEXT NOT NULL,
            ord REAL
        );
        CREATE INDEX idx_dim_from ON dimensions(from_el);

        CREATE TABLE elrs (
            uri TEXT PRIMARY KEY,
            definition TEXT
        );

        -- FTS index over names + labels for the matcher's retrieval stage
        CREATE VIRTUAL TABLE element_search USING fts5(
            element_name, standard_label, all_labels, documentation
        );
        """
    )
    return con


# ---------------------------------------------------------------- helpers
def localname(clark_or_qname: str) -> str:
    """'in-ca:RevenueFromOperations' or '{ns}Revenue' -> local name."""
    if clark_or_qname is None:
        return None
    s = clark_or_qname
    if s.startswith("{"):
        return s.split("}", 1)[1]
    return s.split(":")[-1]


def href_to_element(href: str) -> str:
    """'Schema.xsd#in-ca_RevenueFromOperations' -> 'RevenueFromOperations'."""
    frag = href.split("#")[-1]
    # MCA ids look like 'in-ca_ElementName' — strip the prefix part once
    m = re.match(r"^[A-Za-z0-9.\-]+_(.+)$", frag)
    return m.group(1) if m else frag


def find_files(root: str):
    xsds, linkbases = [], []
    for dirpath, _, files in os.walk(root):
        for f in files:
            p = os.path.join(dirpath, f)
            if f.lower().endswith(".xsd"):
                xsds.append(p)
            elif f.lower().endswith(".xml"):
                # linkbases are .xml files containing link:linkbase root
                linkbases.append(p)
    return xsds, linkbases


# ---------------------------------------------------------------- parsers
def parse_xsd(path: str, con: sqlite3.Connection) -> int:
    tree = etree.parse(path)
    root = tree.getroot()
    tns = root.get("targetNamespace", "")
    # prefix for this namespace, from root nsmap
    prefix = next((p for p, u in root.nsmap.items() if u == tns and p), "")
    count = 0
    for el in root.iter("{%s}element" % NS["xsd"]):
        name = el.get("name")
        if not name:
            continue
        subst = el.get("substitutionGroup", "")
        dtype = el.get("type", "")
        period = el.get("{%s}periodType" % NS["xbrli"])
        balance = el.get("{%s}balance" % NS["xbrli"])
        abstract = 1 if el.get("abstract") == "true" else 0
        nillable = 0 if el.get("nillable") == "false" else 1
        is_tb = 1 if "textBlock" in dtype or "TextBlock" in name else 0
        qname = f"{prefix}:{name}" if prefix else name
        try:
            con.execute(
                "INSERT OR IGNORE INTO elements(name,qname,namespace,data_type,"
                "period_type,balance,abstract,nillable,substitution_group,"
                "is_text_block,source_file) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                (name, qname, tns, localname(dtype), period, balance, abstract,
                 nillable, localname(subst), is_tb, os.path.basename(path)),
            )
            count += 1
        except sqlite3.Error:
            pass
    # roleTypes (ELR definitions) can live in the schema too
    for rt in root.iter("{%s}roleType" % NS["link"]):
        uri = rt.get("roleURI")
        dfn = rt.findtext("{%s}definition" % NS["link"], default="")
        if uri:
            con.execute("INSERT OR REPLACE INTO elrs(uri,definition) VALUES(?,?)",
                        (uri, dfn))
    return count


def _locator_map(link_el) -> dict:
    """Map xlink:label -> element local name within one extended link."""
    locs = {}
    for loc in link_el.iter("{%s}loc" % NS["link"]):
        lab = loc.get("{%s}label" % NS["xlink"])
        href = loc.get("{%s}href" % NS["xlink"])
        if lab and href:
            locs[lab] = href_to_element(href)
    return locs


def parse_label_linkbase(path: str, con: sqlite3.Connection) -> int:
    tree = etree.parse(path)
    count = 0
    for llink in tree.iter("{%s}labelLink" % NS["link"]):
        locs = _locator_map(llink)
        labels = {}  # xlink:label of label resource -> (role, lang, text)
        for lab in llink.iter("{%s}label" % NS["link"]):
            l = lab.get("{%s}label" % NS["xlink"])
            role = (lab.get("{%s}role" % NS["xlink"]) or "").split("/")[-1] or "label"
            lang = lab.get("{http://www.w3.org/XML/1998/namespace}lang", "en")
            labels.setdefault(l, []).append((role, lang, lab.text or ""))
        for arc in llink.iter("{%s}labelArc" % NS["link"]):
            f = arc.get("{%s}from" % NS["xlink"])
            t = arc.get("{%s}to" % NS["xlink"])
            el = locs.get(f)
            for role, lang, text in labels.get(t, []):
                if el and text:
                    con.execute(
                        "INSERT INTO labels(element_name,role,lang,label) "
                        "VALUES(?,?,?,?)", (el, role, lang, text.strip()))
                    count += 1
    return count


def parse_presentation_linkbase(path: str, con: sqlite3.Connection) -> int:
    tree = etree.parse(path)
    count = 0
    for plink in tree.iter("{%s}presentationLink" % NS["link"]):
        elr = plink.get("{%s}role" % NS["xlink"], "")
        locs = _locator_map(plink)
        for arc in plink.iter("{%s}presentationArc" % NS["link"]):
            parent = locs.get(arc.get("{%s}from" % NS["xlink"]))
            child = locs.get(arc.get("{%s}to" % NS["xlink"]))
            if child:
                con.execute(
                    "INSERT INTO presentation(elr,parent,child,ord,preferred_label)"
                    " VALUES(?,?,?,?,?)",
                    (elr, parent, child,
                     float(arc.get("order", 0) or 0),
                     (arc.get("preferredLabel") or "").split("/")[-1] or None))
                count += 1
    return count


def parse_calculation_linkbase(path: str, con: sqlite3.Connection) -> int:
    tree = etree.parse(path)
    count = 0
    for clink in tree.iter("{%s}calculationLink" % NS["link"]):
        elr = clink.get("{%s}role" % NS["xlink"], "")
        locs = _locator_map(clink)
        for arc in clink.iter("{%s}calculationArc" % NS["link"]):
            parent = locs.get(arc.get("{%s}from" % NS["xlink"]))
            child = locs.get(arc.get("{%s}to" % NS["xlink"]))
            w = arc.get("weight")
            if parent and child and w is not None:
                con.execute(
                    "INSERT INTO calculation(elr,parent,child,weight,ord) "
                    "VALUES(?,?,?,?,?)",
                    (elr, parent, child, float(w),
                     float(arc.get("order", 0) or 0)))
                count += 1
    return count


def parse_definition_linkbase(path: str, con: sqlite3.Connection) -> int:
    tree = etree.parse(path)
    count = 0
    for dlink in tree.iter("{%s}definitionLink" % NS["link"]):
        elr = dlink.get("{%s}role" % NS["xlink"], "")
        locs = _locator_map(dlink)
        for arc in dlink.iter("{%s}definitionArc" % NS["link"]):
            arcrole = (arc.get("{%s}arcrole" % NS["xlink"]) or "").split("/")[-1]
            f = locs.get(arc.get("{%s}from" % NS["xlink"]))
            t = locs.get(arc.get("{%s}to" % NS["xlink"]))
            if f and t:
                con.execute(
                    "INSERT INTO dimensions(elr,arcrole,from_el,to_el,ord) "
                    "VALUES(?,?,?,?,?)",
                    (elr, arcrole, f, t, float(arc.get("order", 0) or 0)))
                count += 1
    return count


# ---------------------------------------------------------------- FTS build
def build_search_index(con: sqlite3.Connection):
    rows = con.execute("SELECT name FROM elements WHERE abstract=0").fetchall()
    for (name,) in rows:
        labs = con.execute(
            "SELECT role, label FROM labels WHERE element_name=? AND lang='en'",
            (name,)).fetchall()
        std = next((l for r, l in labs if r == "label"), "")
        doc = next((l for r, l in labs if r == "documentation"), "")
        all_l = " | ".join(l for _, l in labs)
        # also split CamelCase element name into words for retrieval
        words = re.sub(r"(?<!^)(?=[A-Z])", " ", name)
        con.execute(
            "INSERT INTO element_search(element_name,standard_label,"
            "all_labels,documentation) VALUES(?,?,?,?)",
            (name + " " + words, std, all_l, doc))


# ---------------------------------------------------------------- classify
def classify_linkbase(path: str) -> str:
    """Peek at a .xml file to see which linkbase types it contains."""
    kinds = set()
    try:
        for _, el in etree.iterparse(path, events=("start",)):
            tag = etree.QName(el).localname
            if tag in ("labelLink", "presentationLink",
                       "calculationLink", "definitionLink", "referenceLink"):
                kinds.add(tag)
            if len(kinds) and el.getparent() is None:
                break
            el.clear()
    except etree.XMLSyntaxError:
        pass
    return kinds


# ---------------------------------------------------------------- main
def index_taxonomy(taxonomy_dir: str, db_path: str) -> dict:
    con = build_db(db_path)
    xsds, xmls = find_files(taxonomy_dir)
    stats = {"xsd_files": len(xsds), "elements": 0, "labels": 0,
             "presentation_arcs": 0, "calculation_arcs": 0,
             "definition_arcs": 0}
    for p in xsds:
        stats["elements"] += parse_xsd(p, con)
    for p in xmls:
        kinds = classify_linkbase(p)
        if "labelLink" in kinds:
            stats["labels"] += parse_label_linkbase(p, con)
        if "presentationLink" in kinds:
            stats["presentation_arcs"] += parse_presentation_linkbase(p, con)
        if "calculationLink" in kinds:
            stats["calculation_arcs"] += parse_calculation_linkbase(p, con)
        if "definitionLink" in kinds:
            stats["definition_arcs"] += parse_definition_linkbase(p, con)
    build_search_index(con)
    con.commit()
    stats["db"] = db_path
    return stats


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(1)
    s = index_taxonomy(sys.argv[1], sys.argv[2])
    print(json.dumps(s, indent=2))
