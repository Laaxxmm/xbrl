"""
Instance diff harness — Loop C's backbone (HANDOFF Section 5).

Compares two XBRL instance documents as MULTISETS of facts, where each fact
is the tuple:

    (element, context-signature, unit-signature, normalized value)

This is a *semantic* comparison, deliberately blind to everything that two
correct-but-differently-authored instances may legitimately disagree on:
  - context ids and unit ids (software-specific: "I2023", "Shares", "Pure"…);
  - element/QName prefixes and measure prefixes (resolved to namespace URIs,
    and an unprefixed measure like "shares" resolves via the default ns);
  - numeric formatting ("1234.00" == "1234"); pretty-print whitespace;
  - the order of facts, contexts, units, and dimensions.

It catches what actually matters: a missing/extra fact, a wrong value, a
fact in the wrong period or under the wrong dimension, a wrong unit.

CLI:  python -m tests.regression.diff_instances a.xml b.xml
"""

import sys
from collections import Counter
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

from lxml import etree

XBRLI = "http://www.xbrl.org/2003/instance"
XBRLDI = "http://xbrl.org/2006/xbrldi"
XSI = "http://www.w3.org/2001/XMLSchema-instance"
LINK = "http://www.xbrl.org/2003/linkbase"
XLINK = "http://www.w3.org/1999/xlink"


def _resolve_text_qname(qname_text: str, nsmap: dict) -> tuple:
    """Resolve a QName appearing as element text / attribute value (e.g.
    'in-gaap:EquityShares1Member', or unprefixed 'shares') to (uri, local)
    using the element's in-scope namespaces (including the default ns)."""
    qname_text = (qname_text or "").strip()
    if ":" in qname_text:
        prefix, local = qname_text.split(":", 1)
        return (nsmap.get(prefix, prefix), local)
    return (nsmap.get(None), qname_text)


def _norm_value(text):
    """Canonicalize a fact value so formatting differences don't show as diffs.
    Numbers compare by Decimal; text compares stripped."""
    if text is None:
        return None
    s = text.strip()
    try:
        d = Decimal(s)
        return ("num", format(d.normalize(), "f"))
    except (InvalidOperation, ValueError):
        return ("text", s)


def _context_signatures(root) -> dict:
    """context id -> signature (period + frozenset of dimensions). Dimensions
    are read wherever they sit — entity/segment OR scenario — so the two
    placements compare equal."""
    sigs = {}
    for ctx in root.findall(f"{{{XBRLI}}}context"):
        period = ctx.find(f"{{{XBRLI}}}period")
        instant = period.find(f"{{{XBRLI}}}instant")
        if instant is not None:
            per = ("instant", (instant.text or "").strip())
        else:
            start = period.find(f"{{{XBRLI}}}startDate")
            end = period.find(f"{{{XBRLI}}}endDate")
            per = ("duration", (start.text or "").strip(), (end.text or "").strip())

        dims = []
        for em in ctx.iter(f"{{{XBRLDI}}}explicitMember"):
            axis = _resolve_text_qname(em.get("dimension"), em.nsmap)
            member = _resolve_text_qname(em.text, em.nsmap)
            dims.append(("explicit", axis, member))
        for tm in ctx.iter(f"{{{XBRLDI}}}typedMember"):
            axis = _resolve_text_qname(tm.get("dimension"), tm.nsmap)
            child = next((c for c in tm if isinstance(c.tag, str)), None)
            if child is not None:
                q = etree.QName(child)
                dom = (q.namespace, q.localname)
                dims.append(("typed", axis, dom, (child.text or "").strip()))
            else:
                dims.append(("typed", axis, None, None))
        sigs[ctx.get("id")] = (per, frozenset(dims))
    return sigs


def _unit_signatures(root) -> dict:
    """unit id -> measure signature (prefixes resolved to namespace URIs)."""
    sigs = {}
    for u in root.findall(f"{{{XBRLI}}}unit"):
        divide = u.find(f"{{{XBRLI}}}divide")
        if divide is not None:
            num = divide.find(
                f"{{{XBRLI}}}unitNumerator/{{{XBRLI}}}measure")
            den = divide.find(
                f"{{{XBRLI}}}unitDenominator/{{{XBRLI}}}measure")
            sig = ("divide",
                   _resolve_text_qname(num.text, num.nsmap),
                   _resolve_text_qname(den.text, den.nsmap))
        else:
            m = u.find(f"{{{XBRLI}}}measure")
            sig = ("simple", _resolve_text_qname(m.text, m.nsmap))
        sigs[u.get("id")] = sig
    return sigs


@dataclass
class Fact:
    element: tuple          # (namespace_uri, local)
    context: tuple          # context signature
    unit: tuple             # unit signature, or None
    value: tuple            # normalized value, or None (nil)

    def __hash__(self):
        return hash((self.element, self.context, self.unit, self.value))


def _inner_text(el) -> str:
    """Element content (text + serialized children), whitespace-collapsed —
    so an escaped-text footnote and a child-element one compare equal."""
    parts = [el.text or ""]
    for c in el:
        parts.append(etree.tostring(c, encoding="unicode"))
    return " ".join("".join(parts).split())


def _footnote_facts(root, ctx_sigs: dict, fact_sig_by_id: dict) -> list:
    """Each footnote as a synthetic Fact keyed by its TARGET fact's signature
    (element + context) and normalized text, so comparison survives id
    renaming. unit is the '__footnote__' marker to keep these out of the real
    fact space."""
    out = []
    for fl in root.iter(f"{{{LINK}}}footnoteLink"):
        loc_target = {loc.get(f"{{{XLINK}}}label"):
                      loc.get(f"{{{XLINK}}}href", "").lstrip("#")
                      for loc in fl.findall(f"{{{LINK}}}loc")}
        fn_text = {fn.get(f"{{{XLINK}}}label"): _inner_text(fn)
                   for fn in fl.findall(f"{{{LINK}}}footnote")}
        for arc in fl.findall(f"{{{LINK}}}footnoteArc"):
            fid = loc_target.get(arc.get(f"{{{XLINK}}}from"))
            text = fn_text.get(arc.get(f"{{{XLINK}}}to"))
            if fid is None or text is None:
                continue
            elem, ctx = fact_sig_by_id.get(
                fid, (("__MISSING_FACT__", fid), ("__MISSING_FACT__", fid)))
            out.append(Fact(element=elem, context=ctx, unit="__footnote__",
                            value=("footnote", text)))
    return out


def fact_multiset(path: str) -> Counter:
    """Every fact (element carrying a contextRef) as a multiset of Fact, plus a
    synthetic Fact per footnote so a dropped/changed footnote shows as a diff."""
    root = etree.parse(path).getroot()
    ctx_sigs = _context_signatures(root)
    unit_sigs = _unit_signatures(root)
    facts = Counter()
    fact_sig_by_id = {}
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        cref = el.get("contextRef")
        if cref is None:
            continue
        q = etree.QName(el)
        uref = el.get("unitRef")
        nil = el.get(f"{{{XSI}}}nil") == "true"
        elem = (q.namespace, q.localname)
        ctx = ctx_sigs.get(cref, ("__MISSING_CONTEXT__", cref))
        fact = Fact(
            element=elem, context=ctx,
            unit=unit_sigs.get(uref) if uref else None,
            value=None if nil else _norm_value(el.text),
        )
        facts[fact] += 1
        if el.get("id") is not None:
            fact_sig_by_id[el.get("id")] = (elem, ctx)
    for fn in _footnote_facts(root, ctx_sigs, fact_sig_by_id):
        facts[fn] += 1
    return facts


@dataclass
class DiffResult:
    only_in_a: Counter       # facts in A missing/under-counted in B
    only_in_b: Counter       # facts in B missing/under-counted in A
    count_a: int
    count_b: int

    @property
    def clean(self) -> bool:
        return not self.only_in_a and not self.only_in_b

    def summary(self) -> str:
        if self.clean:
            return f"CLEAN — {self.count_a} facts match ({self.count_b} in B)"
        lines = [f"DIFF — A={self.count_a} facts, B={self.count_b} facts",
                 f"  only in A: {sum(self.only_in_a.values())}",
                 f"  only in B: {sum(self.only_in_b.values())}"]
        for f, n in list(self.only_in_a.items())[:20]:
            lines.append(f"   A-only x{n}: {f.element[1]} {f.context} "
                         f"unit={f.unit} val={f.value}")
        for f, n in list(self.only_in_b.items())[:20]:
            lines.append(f"   B-only x{n}: {f.element[1]} {f.context} "
                         f"unit={f.unit} val={f.value}")
        return "\n".join(lines)


def diff_instances(path_a: str, path_b: str) -> DiffResult:
    a = fact_multiset(path_a)
    b = fact_multiset(path_b)
    return DiffResult(only_in_a=a - b, only_in_b=b - a,
                      count_a=sum(a.values()), count_b=sum(b.values()))


def _main():
    if len(sys.argv) != 3:
        print(__doc__)
        sys.exit(2)
    res = diff_instances(sys.argv[1], sys.argv[2])
    print(res.summary())
    sys.exit(0 if res.clean else 1)


if __name__ == "__main__":
    _main()
