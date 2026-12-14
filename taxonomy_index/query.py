"""
Query layer over the taxonomy index. This is the API the matcher,
review-screen dropdowns, and validators consume.
"""

import re
import sqlite3
import threading


class TaxonomyDB:
    """Read-only access to taxonomy.db.

    ONE CONNECTION PER THREAD. taxonomy.db never changes at runtime, so
    sharing it between the web server's worker threads is safe — but sharing
    a single sqlite3 CONNECTION is not: two threads reading through it at the
    same moment interleave on the same statement state and raise
    "bad parameter or other API misuse", or return a half-built row. A live
    filing hit this repeatedly (8 Dec: the Questions screen fires several
    requests at once), losing the CS's checks and answers to 500s.

    Each thread therefore gets its own connection, made when it first reads.
    `check_same_thread=True` (the default) keeps one connection and SQLite's
    own cross-thread guard, which the tests rely on.
    """

    def __init__(self, db_path: str, check_same_thread: bool = True):
        self.db_path = db_path
        self._guarded = check_same_thread
        self._local = threading.local()
        self._first = self._connect()

    def _connect(self):
        con = sqlite3.connect(self.db_path, check_same_thread=self._guarded)
        con.row_factory = sqlite3.Row
        return con

    @property
    def con(self):
        """This thread's connection (the one and only one when guarded)."""
        if self._guarded:
            return self._first
        con = getattr(self._local, "con", None)
        if con is None:
            con = self._local.con = self._connect()
        return con

    # ---- retrieval for the constrained matcher -------------------------
    def search(self, query: str, limit: int = 15, monetary_only: bool = False):
        """FTS search over element names + labels. Returns candidate list
        the LLM classifier chooses among — it never free-generates names."""
        q = " OR ".join(re.findall(r"[A-Za-z]{3,}", query)) or query
        rows = self.con.execute(
            """SELECT s.element_name, s.standard_label,
                      e.data_type, e.period_type, e.balance, e.is_text_block,
                      bm25(element_search) AS rank
               FROM element_search s
               JOIN elements e ON e.name = TRIM(SUBSTR(s.element_name,1,
                    CASE WHEN INSTR(s.element_name,' ')>0
                         THEN INSTR(s.element_name,' ')-1
                         ELSE LENGTH(s.element_name) END))
               WHERE element_search MATCH ?
               ORDER BY rank LIMIT ?""", (q, limit * 3)).fetchall()
        out = []
        for r in rows:
            if monetary_only and r["data_type"] != "monetaryItemType":
                continue
            out.append(dict(r))
            if len(out) >= limit:
                break
        return out

    def element(self, name: str):
        r = self.con.execute("SELECT * FROM elements WHERE name=?",
                             (name,)).fetchone()
        return dict(r) if r else None

    def labels(self, name: str):
        return [dict(r) for r in self.con.execute(
            "SELECT role,lang,label FROM labels WHERE element_name=?",
            (name,))]

    # ---- calculation validation ----------------------------------------
    def calc_children(self, parent: str):
        """For rollup checks: parent = sum(weight_i * child_i)."""
        return [dict(r) for r in self.con.execute(
            "SELECT elr, child, weight FROM calculation WHERE parent=? "
            "ORDER BY ord", (parent,))]

    # ---- presentation / preview ----------------------------------------
    def statement_tree(self, elr: str):
        rows = self.con.execute(
            "SELECT parent, child, ord, preferred_label FROM presentation "
            "WHERE elr=? ORDER BY ord", (elr,)).fetchall()
        return [dict(r) for r in rows]

    def elrs(self):
        return [dict(r) for r in self.con.execute(
            "SELECT uri, definition FROM elrs ORDER BY definition")]

    # ---- dimensions ------------------------------------------------------
    def axis_default(self, axis: str):
        """An axis's DEFAULT member (its dimension-default arc), or None.

        XBRL forbids a default member from ever appearing in a context: a
        fact without the axis already means that member. MCA's validator
        rejects the whole table when one does appear ("the default member
        dimension … must never appear in the context"), so nothing may file
        it and nothing may offer it as a choice."""
        r = self.con.execute(
            "SELECT to_el FROM dimensions WHERE from_el=? AND "
            "arcrole='dimension-default' LIMIT 1", (axis,)).fetchone()
        return r["to_el"] if r else None

    def axis_members(self, axis: str):
        """Walk dimension-domain then domain-member arcs to list valid
        members for an axis — feeds context generation."""
        members, frontier = [], [axis]
        seen = set()
        while frontier:
            cur = frontier.pop()
            for r in self.con.execute(
                "SELECT to_el, arcrole FROM dimensions WHERE from_el=? AND "
                "arcrole IN ('dimension-domain','domain-member')", (cur,)):
                if r["to_el"] not in seen:
                    seen.add(r["to_el"])
                    members.append(r["to_el"])
                    frontier.append(r["to_el"])
        return members

    def typed_domain(self, name: str):
        """Typed-dimension domain (e.g. the directors/auditors domains an
        axis points at via xbrldt:typedDomainRef) — feeds typed contexts."""
        r = self.con.execute("SELECT * FROM typed_domains WHERE name=?",
                             (name,)).fetchone()
        return dict(r) if r else None

    def type_facets(self, type_name: str) -> dict:
        """Restriction facets of a custom item type, e.g. IndustryType ->
        {"enumeration": [...]}, PANNumber -> {"length": ["10"], "pattern":
        [...]}. Empty for built-in XBRL types."""
        out = {}
        for r in self.con.execute(
                "SELECT facet, value FROM type_facets WHERE type_name=? "
                "ORDER BY ord", (type_name,)):
            out.setdefault(r["facet"], []).append(r["value"])
        return out

    def stats(self):
        s = {}
        for t in ("elements", "labels", "presentation", "calculation",
                  "dimensions", "elrs", "typed_domains", "type_facets"):
            s[t] = self.con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
        return s
