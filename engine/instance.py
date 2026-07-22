"""
Instance emission — the engine's fail-closed boundary (HANDOFF Section 4.4).

Every fact is verified against taxonomy.db before it can appear in the
output. The builder RAISES (never warns, never drops) on:
  - an element absent from taxonomy.db;
  - a period-type mismatch (a duration element in an instant context, or vice
    versa) — structurally invalid XBRL the MCA tool would reject;
  - a numeric element with no unit, or a non-numeric element carrying one;
  - a context dimension whose axis/member/typed-domain is absent from the DB;
  - a fact referencing an undefined context or unit.

Dimensions are emitted in xbrli:scenario (the MCA-accepted golden filing uses
scenario; the legacy code's xbrli:segment was wrong for this taxonomy).
"""

from typing import List
from lxml import etree

from engine.namespaces import (
    NAMESPACES, clark, split_qname, resolve_qname, CIN_SCHEME,
    DEFAULT_TAXONOMY_URL)
from engine.facts import Unit, Fact, is_numeric
from engine.contexts import Context, ExplicitDim, TypedDim


class EmissionError(Exception):
    """A fact/context/unit failed DB verification. Fail closed — never emit."""


class InstanceBuilder:
    def __init__(self, db, taxonomy_url: str = DEFAULT_TAXONOMY_URL):
        self.db = db
        self.taxonomy_url = taxonomy_url

    # ---- verification (fail closed) -----------------------------------
    def _verify_element_in_db(self, local: str):
        e = self.db.element(local)
        if e is None:
            raise EmissionError(f"element {local!r} not in taxonomy.db")
        return e

    def _verify_context_dims(self, ctx: Context):
        for d in ctx.dims:
            try:
                resolve_qname(d.axis)
            except KeyError as ex:
                raise EmissionError(str(ex))
            self._verify_element_in_db(split_qname(d.axis)[1])
            if isinstance(d, ExplicitDim):
                self._verify_element_in_db(split_qname(d.member)[1])
            else:
                dom_local = split_qname(d.domain)[1]
                if self.db.typed_domain(dom_local) is None:
                    raise EmissionError(
                        f"typed domain {d.domain!r} not in taxonomy.db")

    def _verify(self, contexts: List[Context], units: List[Unit],
                facts: List[Fact]):
        ctx_by_id = {c.id: c for c in contexts}
        unit_ids = {u.id for u in units}
        for c in contexts:
            self._verify_context_dims(c)
        for f in facts:
            e = self._verify_element_in_db(f.element)
            ctx = ctx_by_id.get(f.context_id)
            if ctx is None:
                raise EmissionError(
                    f"fact {f.element!r} references undefined context "
                    f"{f.context_id!r}")
            ctx_kind = ctx.period[0]                    # instant | duration
            if e["period_type"] != ctx_kind:
                raise EmissionError(
                    f"period mismatch: {f.element} is {e['period_type']} but "
                    f"context {f.context_id} is {ctx_kind}")
            if f.is_nil:
                continue
            if is_numeric(e["data_type"]):
                if f.unit_id is None:
                    raise EmissionError(
                        f"numeric {f.element} ({e['data_type']}) has no unit")
                if f.unit_id not in unit_ids:
                    raise EmissionError(
                        f"fact {f.element} references undefined unit "
                        f"{f.unit_id!r}")
            elif f.unit_id is not None:
                raise EmissionError(
                    f"non-numeric {f.element} ({e['data_type']}) must not "
                    f"carry a unit")

    # ---- emission ------------------------------------------------------
    def build(self, cin: str, contexts: List[Context], units: List[Unit],
              facts: List[Fact]) -> etree._Element:
        self._verify(contexts, units, facts)

        # Match the MCA-accepted golden header exactly: declare xbrli both as
        # the default namespace and the xbrli prefix, and reference the
        # taxonomy ONLY via link:schemaRef. We deliberately do NOT emit an
        # xsi:schemaLocation — that generic-XSD hint makes a Xerces/Java
        # validator (the MCA tool) try to fetch the schema URL directly,
        # bypassing its local taxonomy catalogue, and fail offline
        # ("schema_reference.4: Failed to read schema document ...").
        # no default namespace: xbrli-prefixed root/contexts/units, exactly the
        # shape of MCA-accepted filings (<xbrli:xbrl>, <xbrli:context>, ...)
        nsmap = dict(NAMESPACES)
        nsmap.pop(None, None)
        root = etree.Element(clark("xbrli", "xbrl"), nsmap=nsmap)
        etree.SubElement(root, clark("link", "schemaRef"), {
            clark("xlink", "type"): "simple",
            clark("xlink", "href"): self.taxonomy_url})

        for c in contexts:
            root.append(self._context_el(c))
        for u in units:
            root.append(self._unit_el(u))
        footnoted = []
        for n, f in enumerate(facts, start=1):
            fact_el = self._fact_el(f)
            # every fact carries an id (accepted filings tag all facts; ids
            # also let a footnote arc target any fact later)
            fid = f.fact_id or f"F{n}"
            fact_el.set("id", fid)
            if f.footnote is not None:
                footnoted.append((fid, f.footnote))
            root.append(fact_el)
        if footnoted:
            root.append(self._footnote_link(footnoted))
        return root

    def _footnote_link(self, footnoted) -> etree._Element:
        """Rebuild the single link:footnoteLink (loc/footnote/footnoteArc) for
        every fact carrying a footnote, using the golden's roles/arcrole."""
        fl = etree.Element(clark("link", "footnoteLink"), {
            clark("xlink", "type"): "extended",
            clark("xlink", "role"): "http://www.xbrl.org/2003/role/link"})
        arcs = []
        for i, (fid, html) in enumerate(footnoted):
            vlabel, flabel = f"value_{i}", f"footnote_{i}"
            etree.SubElement(fl, clark("link", "loc"), {
                clark("xlink", "type"): "locator",
                clark("xlink", "href"): f"#{fid}",
                clark("xlink", "label"): vlabel})
            fn = etree.SubElement(fl, clark("link", "footnote"), {
                clark("xlink", "type"): "resource",
                clark("xlink", "label"): flabel,
                clark("xlink", "role"): "http://www.xbrl.org/2003/role/footnote",
                "{http://www.w3.org/XML/1998/namespace}lang": "en"})
            fn.text = html                       # verbatim XHTML fragment
            arcs.append((vlabel, flabel))
        for vlabel, flabel in arcs:
            etree.SubElement(fl, clark("link", "footnoteArc"), {
                clark("xlink", "type"): "arc",
                clark("xlink", "arcrole"):
                    "http://www.xbrl.org/2003/arcrole/fact-footnote",
                clark("xlink", "from"): vlabel,
                clark("xlink", "to"): flabel})
        return fl

    def _context_el(self, c: Context) -> etree._Element:
        ctx = etree.Element(clark("xbrli", "context"), {"id": c.id})
        entity = etree.SubElement(ctx, clark("xbrli", "entity"))
        ident = etree.SubElement(entity, clark("xbrli", "identifier"),
                                 {"scheme": c.entity_scheme})
        ident.text = c.entity_cin
        period = etree.SubElement(ctx, clark("xbrli", "period"))
        if c.period[0] == "instant":
            etree.SubElement(period, clark("xbrli", "instant")).text = \
                _iso(c.period[1])
        else:
            etree.SubElement(period, clark("xbrli", "startDate")).text = \
                _iso(c.period[1])
            etree.SubElement(period, clark("xbrli", "endDate")).text = \
                _iso(c.period[2])
        if c.dims:
            # golden filing uses scenario (NOT the legacy's segment)
            scenario = etree.SubElement(ctx, clark("xbrli", "scenario"))
            for d in c.dims:
                self._dim_el(scenario, d)
        return ctx

    def _dim_el(self, parent, d):
        if isinstance(d, ExplicitDim):
            em = etree.SubElement(parent, clark("xbrldi", "explicitMember"),
                                  {"dimension": d.axis})
            em.text = d.member
        else:
            tm = etree.SubElement(parent, clark("xbrldi", "typedMember"),
                                  {"dimension": d.axis})
            prefix, local = split_qname(d.domain)
            dom = etree.SubElement(tm, clark(prefix, local))
            dom.text = str(d.value)

    @staticmethod
    def _measure(text: str) -> str:
        """A measure QName resolves against in-scope namespaces. Source files
        with a default xbrli namespace may carry bare measures ('shares');
        our document declares no default namespace, so bare must become
        explicit ('xbrli:shares') to keep the same meaning."""
        return text if ":" in text else f"xbrli:{text}"

    def _unit_el(self, u: Unit) -> etree._Element:
        unit = etree.Element(clark("xbrli", "unit"), {"id": u.id})
        if u.is_compound():
            divide = etree.SubElement(unit, clark("xbrli", "divide"))
            num = etree.SubElement(divide, clark("xbrli", "unitNumerator"))
            etree.SubElement(num, clark("xbrli", "measure")).text = self._measure(u.numerator)
            den = etree.SubElement(divide, clark("xbrli", "unitDenominator"))
            etree.SubElement(den, clark("xbrli", "measure")).text = self._measure(u.denominator)
        else:
            etree.SubElement(unit, clark("xbrli", "measure")).text = self._measure(u.measure)
        return unit

    def _fact_el(self, f: Fact) -> etree._Element:
        e = self.db.element(f.element)
        prefix, local = split_qname(e["qname"])
        el = etree.Element(clark(prefix, local), {"contextRef": f.context_id})
        if f.is_nil:
            el.set(clark("xsi", "nil"), "true")
            return el
        if f.unit_id:
            el.set("unitRef", f.unit_id)
        if f.decimals is not None:
            el.set("decimals", str(f.decimals))
        if f.value is not None:
            el.text = "true" if f.value is True else (
                "false" if f.value is False else str(f.value))
        return el

    # ---- serialization -------------------------------------------------
    def to_bytes(self, cin, contexts, units, facts, pretty=True) -> bytes:
        root = self.build(cin, contexts, units, facts)
        return etree.tostring(root, pretty_print=pretty, xml_declaration=True,
                              encoding="UTF-8")

    def save(self, path, cin, contexts, units, facts, pretty=True):
        root = self.build(cin, contexts, units, facts)
        etree.ElementTree(root).write(str(path), pretty_print=pretty,
                                      xml_declaration=True, encoding="UTF-8")
        return path


def _iso(d):
    from datetime import date
    return d.isoformat() if isinstance(d, date) else str(d)
