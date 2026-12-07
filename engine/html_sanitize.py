"""Sanitise HTML for MCA text-block facts.

MCA's V5.1 HTML checker accepts the generic HTML vocabulary the accepted
filings use (`span`, `br`, `p`, `table`, `thead`, `tbody`, `tr`, `td`, `th`,
lists) and rejects presentation tags such as `<b>` (seen on Skynet's auditor
text block: "Invalid content was found starting with element 'b'. One of
'{http://www.mca.gov.in/XBRL/HTML}genericElement' is expected").

Every text block is reduced to that vocabulary: one outer `span`, no
attributes, bold/italic/underline tags converted to `span`, div/section to
`p`, scripts/styles dropped, unknown inline tags unwrapped to `span`.
"""

from lxml import etree, html

# Tags the reference accepted filings use. Extend only with evidence.
ALLOWED = {
    "span", "br", "p", "table", "thead", "tbody", "tfoot", "tr", "td", "th",
    "ul", "ol", "li", "sup", "sub", "em", "strong", "b", "i", "u",
}
# Tags that carry formatting but are invalid for MCA: keep the text, drop
# the tag. `em`/`strong` are also converted rather than dropped.
CONVERT = {"b": "span", "strong": "span", "i": "span", "em": "span",
           "u": "span", "div": "p", "section": "p", "article": "p",
           "header": "p", "footer": "p"}
DROP = {"script", "style", "meta", "link", "head", "title", "iframe",
        "object", "embed", "form", "input", "button", "select", "textarea"}


def sanitize_text_block(value) -> str:
    """A text block as MCA accepts it, or the original text if unparseable."""
    if value is None or value == "":
        return value
    text = str(value)
    try:
        root = html.fragment_fromstring(text, create_parent="span")
    except (etree.ParserError, etree.XMLSyntaxError, ValueError):
        root = html.fragment_fromstring(html.escape(text), create_parent="span")

    for el in list(root.iter()):
        if not isinstance(el.tag, str):
            continue
        name = etree.QName(el).localname.lower()
        el.attrib.clear()                       # MCA wants generic elements
        if name in DROP:
            el.drop_tree()
            continue
        if name in CONVERT:
            el.tag = CONVERT[name]
            continue
        if name not in ALLOWED:
            el.tag = "span"
    if etree.QName(root).localname.lower() != "span":
        outer = etree.Element("span")
        outer.append(root)
        root = outer
    return etree.tostring(root, encoding="unicode")
