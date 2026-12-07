"""MCA text-block HTML sanitisation (V5.1 error 45: `<b>` is not allowed)."""

from lxml import etree, html

from engine.html_sanitize import sanitize_text_block


def _tags(value):
    root = html.fragment_fromstring(value)
    return [etree.QName(e).localname for e in root.iter() if isinstance(e.tag, str)]


def test_bold_and_paragraphs_become_generic_elements_with_one_root():
    out = sanitize_text_block("<p><b>Bold heading</b></p><p>Body</p>")
    root = html.fragment_fromstring(out)
    assert etree.QName(root).localname == "span"     # one outer root
    assert "b" not in _tags(out) and "strong" not in _tags(out)
    assert "Bold heading" in out and "Body" in out


def test_attributes_are_removed_and_tables_survive():
    out = sanitize_text_block(
        '<span class="x" style="color:red">A</span>'
        '<table class="bordered"><tr><td>1</td></tr></table>')
    assert "class=" not in out and "style=" not in out
    assert "table" in _tags(out) and "td" in _tags(out)
    assert etree.QName(html.fragment_fromstring(out)).localname == "span"


def test_scripts_are_dropped_and_unknown_tags_unwrapped():
    out = sanitize_text_block('<script>alert(1)</script><marquee>Hi</marquee>')
    assert "script" not in _tags(out) and "marquee" not in _tags(out)
    assert "Hi" in out


def test_plain_text_is_escaped_inside_a_span():
    out = sanitize_text_block("a < b & c")
    assert etree.QName(html.fragment_fromstring(out)).localname == "span"
    assert "a &lt; b &amp; c" in out
