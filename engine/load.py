"""
Instance loader — parse an XBRL instance into the engine's neutral objects.

Used by Loop C (round-trip), the validators (Phase 5), and the wizard's
"upload last year's XML" path (Phase 6). Preserves periods, dimensions,
units, and values exactly as filed; QNames are re-expressed with the engine's
own prefixes so they are independent of the filing's prefix choices.
"""

from datetime import date

from lxml import etree

from engine.namespaces import NAMESPACES
from engine.facts import Fact, Unit
from engine.contexts import Context, ExplicitDim, TypedDim

XBRLI = NAMESPACES["xbrli"]
XBRLDI = NAMESPACES["xbrldi"]
XSI = NAMESPACES["xsi"]
LINK = NAMESPACES["link"]
XLINK = NAMESPACES["xlink"]
_URI_TO_PREFIX = {u: p for p, u in NAMESPACES.items()}


def _inner_xml(el):
    """Serialize an element's content (text + children) verbatim as a string.
    The golden's footnotes store their XHTML as escaped text, so this returns
    that markup faithfully; re-emitting it as element text round-trips exactly."""
    parts = [el.text or ""]
    for c in el:
        parts.append(etree.tostring(c, encoding="unicode"))
    return "".join(parts)


def _qname(text, nsmap):
    """Resolve a QName (or unprefixed name) against nsmap, re-expressed with
    the engine's prefix for that namespace."""
    text = (text or "").strip()
    if ":" in text:
        pfx, local = text.split(":", 1)
        uri = nsmap.get(pfx)
    else:
        uri, local = nsmap.get(None), text
    prefix = _URI_TO_PREFIX.get(uri)
    if prefix is None:
        raise KeyError(f"namespace {uri!r} (from {text!r}) not in engine config")
    return f"{prefix}:{local}"


# Hardened parser for user-supplied XML (an uploaded last-year instance is
# untrusted input): no entity resolution (XXE), no DTD fetch, no network,
# no billion-laughs expansion.
_SAFE_PARSER = etree.XMLParser(resolve_entities=False, no_network=True,
                               load_dtd=False, dtd_validation=False,
                               huge_tree=False)

IND_AS_URI = "http://www.icai.org/xbrl/taxonomy/2017-03-31/ind-as"


def instance_taxonomy(path: str):
    """'ind-as' when the instance declares the Ind-AS taxonomy, else None.

    Ind-AS (2017) and C&I (2016) are different taxonomies: an Ind-AS instance
    can never supply elements or figures to a C&I filing. Read the document's
    header for the namespace declaration (always in the root element) without
    parsing the user's XML: Ind-AS uses typed dimensions this engine doesn't
    know, and parsing it raises KeyError deep inside parse_instance."""
    try:
        with open(path, "rb") as fh:
            head = fh.read(2_000_000)
    except OSError:
        return None
    return "ind-as" if IND_AS_URI.encode("ascii") in head else None


def parse_instance(path):
    """XBRL instance -> (cin, [Context], [Unit], [Fact], [footnote dict]).

    footnotes are {"target_fact_id", "html"}; each footnote's html is also
    attached to its target Fact (fact.footnote) so the builder can reconstruct
    the footnoteLink from the facts it emits."""
    root = etree.parse(path, _SAFE_PARSER).getroot()
    cin = root.find(f".//{{{XBRLI}}}identifier").text.strip()

    contexts = []
    for ctx in root.findall(f"{{{XBRLI}}}context"):
        period = ctx.find(f"{{{XBRLI}}}period")
        inst = period.find(f"{{{XBRLI}}}instant")
        if inst is not None:
            per = ("instant", date.fromisoformat(inst.text.strip()))
        else:
            per = ("duration",
                   date.fromisoformat(period.find(f"{{{XBRLI}}}startDate").text.strip()),
                   date.fromisoformat(period.find(f"{{{XBRLI}}}endDate").text.strip()))
        dims = []
        for em in ctx.iter(f"{{{XBRLDI}}}explicitMember"):
            dims.append(ExplicitDim(axis=_qname(em.get("dimension"), em.nsmap),
                                    member=_qname(em.text, em.nsmap)))
        for tm in ctx.iter(f"{{{XBRLDI}}}typedMember"):
            child = next(c for c in tm if isinstance(c.tag, str))
            q = etree.QName(child)
            domain = f"{_URI_TO_PREFIX[q.namespace]}:{q.localname}"
            dims.append(TypedDim(axis=_qname(tm.get("dimension"), tm.nsmap),
                                 domain=domain, value=(child.text or "").strip()))
        contexts.append(Context(id=ctx.get("id"), entity_cin=cin, period=per,
                                dims=tuple(dims)))

    units = []
    for u in root.findall(f"{{{XBRLI}}}unit"):
        div = u.find(f"{{{XBRLI}}}divide")
        if div is not None:
            units.append(Unit(
                id=u.get("id"),
                numerator=div.find(f"{{{XBRLI}}}unitNumerator/{{{XBRLI}}}measure").text.strip(),
                denominator=div.find(f"{{{XBRLI}}}unitDenominator/{{{XBRLI}}}measure").text.strip()))
        else:
            units.append(Unit(id=u.get("id"),
                              measure=u.find(f"{{{XBRLI}}}measure").text.strip()))

    facts = []
    fact_by_id = {}
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        cref = el.get("contextRef")
        if cref is None:
            continue
        q = etree.QName(el)
        nil = el.get(f"{{{XSI}}}nil") == "true"
        f = Fact(
            element=q.localname, context_id=cref,
            value=None if nil else el.text,
            unit_id=el.get("unitRef"), decimals=el.get("decimals"), is_nil=nil,
            fact_id=el.get("id"))
        if f.fact_id is not None:
            fact_by_id[f.fact_id] = f
        facts.append(f)

    footnotes = _parse_footnotes(root, fact_by_id)
    return cin, contexts, units, facts, footnotes


def _parse_footnotes(root, fact_by_id):
    """Resolve loc -> arc -> footnote into a list of {target_fact_id, html},
    attaching each footnote's html to its target Fact."""
    href = f"{{{XLINK}}}href"
    label = f"{{{XLINK}}}label"
    footnotes = []
    for fl in root.iter(f"{{{LINK}}}footnoteLink"):
        # locator label -> target fact id (loc href "#CYTAG4" -> "CYTAG4")
        loc_target = {loc.get(label): loc.get(href, "").lstrip("#")
                      for loc in fl.findall(f"{{{LINK}}}loc")}
        fn_html = {fn.get(label): _inner_xml(fn)
                   for fn in fl.findall(f"{{{LINK}}}footnote")}
        for arc in fl.findall(f"{{{LINK}}}footnoteArc"):
            fact_id = loc_target.get(arc.get(f"{{{XLINK}}}from"))
            html = fn_html.get(arc.get(f"{{{XLINK}}}to"))
            if fact_id is None or html is None:
                continue
            footnotes.append({"target_fact_id": fact_id, "html": html})
            target = fact_by_id.get(fact_id)
            if target is not None:
                target.footnote = html
    return footnotes
