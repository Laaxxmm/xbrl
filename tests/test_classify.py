"""Tests for matcher.classify — constrained, index-only LLM classifier.

No API key or SDK needed: a decide_fn seam injects deterministic raw model
text. The central guardrail under test is that an element can ONLY come
from candidates[index] — never from model free text or an out-of-range index.
"""

import pytest

from matcher.classify import Classifier, ClassifyResult
from matcher.retrieve import Candidate


def make_candidates():
    def c(name, label, period="duration", bal="credit"):
        return Candidate(element=name, qname=f"in-gaap:{name}", namespace="ns",
                         standard_label=label, data_type="monetaryItemType",
                         period_type=period, balance=bal, is_text_block=False,
                         score=1.0, source="fts")
    return [
        c("RevenueFromOperations", "Revenue From Operations"),
        c("RevenueFromSaleOfProducts", "Revenue From Sale Of Products"),
        c("OtherIncome", "Other Income"),
    ]


def fixed(text):
    """decide_fn that always returns the same raw text."""
    return lambda prompt: text


def sequence(*texts):
    """decide_fn that returns each text in turn (then repeats the last)."""
    box = {"i": 0}
    def fn(prompt):
        i = min(box["i"], len(texts) - 1)
        box["i"] += 1
        return texts[i]
    return fn


def test_no_candidates():
    r = Classifier(decide_fn=fixed('{"choice": 0}')).classify("x", [])
    assert r.status == "no_candidates"
    assert r.element is None and r.index is None
    assert r.attempts == 0


def test_basic_choice_by_index():
    cands = make_candidates()
    r = Classifier(decide_fn=fixed('{"choice": 0}')).classify(
        "Revenue from operations", cands)
    assert r.status == "chosen"
    assert r.index == 0
    assert r.element == "RevenueFromOperations"
    assert r.attempts == 1
    assert r.model == "claude-sonnet-4-6"
    assert len(r.prompt_hash) == 64


def test_explicit_decline():
    cands = make_candidates()
    r = Classifier(decide_fn=fixed('{"choice": null}')).classify("mystery", cands)
    assert r.status == "none"
    assert r.element is None


def test_element_only_from_candidates_not_text():
    """Even if the model writes an element name, we use candidates[index]."""
    cands = make_candidates()
    r = Classifier(decide_fn=fixed(
        '{"choice": 2, "element": "TotallyMadeUpElement"}')).classify("x", cands)
    assert r.element == "OtherIncome"      # candidates[2], NOT the model's text
    assert r.index == 2


def test_out_of_range_index_never_selects():
    """A hallucinated/out-of-range index must fail closed, never pick."""
    cands = make_candidates()
    r = Classifier(decide_fn=fixed('{"choice": 99}')).classify("x", cands)
    assert r.status == "parse_failed"
    assert r.element is None
    assert r.attempts == 3                  # 1 + 2 retries, all rejected


def test_choice_by_name_is_invalid():
    """The model must choose by index; a string element name is rejected."""
    cands = make_candidates()
    r = Classifier(decide_fn=fixed('{"choice": "RevenueFromOperations"}')).classify(
        "x", cands)
    assert r.status == "parse_failed"
    assert r.element is None


def test_boolean_choice_rejected():
    cands = make_candidates()
    r = Classifier(decide_fn=fixed('{"choice": true}')).classify("x", cands)
    assert r.status == "parse_failed"


def test_unparseable_fails_closed_after_retries():
    cands = make_candidates()
    r = Classifier(decide_fn=fixed("I think it is revenue, definitely")).classify(
        "x", cands)
    assert r.status == "parse_failed"
    assert r.element is None
    assert r.attempts == 3


def test_recovers_on_retry():
    cands = make_candidates()
    fn = sequence("garbage no json", '{"choice": 1}')
    r = Classifier(decide_fn=fn).classify("x", cands)
    assert r.status == "chosen"
    assert r.index == 1
    assert r.element == "RevenueFromSaleOfProducts"
    assert r.attempts == 2


def test_tolerates_json_fences_and_prose():
    cands = make_candidates()
    raw = 'Sure!\n```json\n{"choice": 0}\n```\nHope that helps.'
    r = Classifier(decide_fn=fixed(raw)).classify("x", cands)
    assert r.status == "chosen" and r.index == 0


def test_retry_cap_respected():
    cands = make_candidates()
    calls = {"n": 0}
    def fn(prompt):
        calls["n"] += 1
        return "nope"
    Classifier(decide_fn=fn, max_retries=2).classify("x", cands)
    assert calls["n"] == 3                  # never exceeds 1 + max_retries


def test_prompt_hash_depends_on_inputs():
    cands = make_candidates()
    clf = Classifier(decide_fn=fixed('{"choice": 0}'))
    h1 = clf.classify("Revenue from operations", cands).prompt_hash
    h2 = clf.classify("Trade receivables", cands).prompt_hash
    assert h1 != h2                          # different label -> different prompt
    # stable for identical inputs
    h3 = clf.classify("Revenue from operations", cands).prompt_hash
    assert h1 == h3


# ---- forced tool-use (live-API path), exercised with a fake client --------
class _ToolUseBlock:
    type = "tool_use"
    def __init__(self, inp):
        self.input = inp


class _TextBlock:
    type = "text"
    text = "I think it's the first one"


class _Msg:
    def __init__(self, blocks):
        self.content = blocks


class _FakeMessages:
    def __init__(self, blocks, captured):
        self._blocks = blocks
        self._captured = captured

    def create(self, **kw):
        self._captured.update(kw)
        return _Msg(self._blocks)


class _FakeClient:
    """Stands in for anthropic.Anthropic(); records the create() kwargs."""
    def __init__(self, blocks):
        self.captured = {}
        self.messages = _FakeMessages(blocks, self.captured)


def test_tool_use_choice_and_forced_schema():
    cands = make_candidates()
    client = _FakeClient([_ToolUseBlock({"choice": 1})])
    r = Classifier(client=client).classify("x", cands)
    assert r.status == "chosen" and r.index == 1
    assert r.element == "RevenueFromSaleOfProducts"
    # the call forced our tool and constrained the index range in the schema
    assert client.captured["tool_choice"] == {"type": "tool", "name": "select_element"}
    schema = client.captured["tools"][0]["input_schema"]["properties"]["choice"]
    assert schema["maximum"] == len(cands) - 1
    assert "null" in schema["type"] and "integer" in schema["type"]
    assert client.captured["temperature"] == 0


def test_tool_use_decline():
    r = Classifier(client=_FakeClient([_ToolUseBlock({"choice": None})])).classify(
        "x", make_candidates())
    assert r.status == "none" and r.element is None


def test_tool_use_out_of_range_fails_closed():
    # the schema would normally prevent this; the code still guards it
    r = Classifier(client=_FakeClient([_ToolUseBlock({"choice": 99})])).classify(
        "x", make_candidates())
    assert r.status == "parse_failed" and r.element is None


def test_no_tool_call_fails_closed():
    # model replied with prose instead of calling the tool -> red flag
    r = Classifier(client=_FakeClient([_TextBlock()])).classify(
        "x", make_candidates())
    assert r.status == "parse_failed" and r.element is None


def test_choice_tool_schema_shape():
    tool = Classifier()._choice_tool(3)
    assert tool["name"] == "select_element"
    props = tool["input_schema"]["properties"]["choice"]
    assert props["minimum"] == 0 and props["maximum"] == 2
    assert tool["input_schema"]["required"] == ["choice"]


def test_module_imports_without_anthropic_sdk():
    """Constructing a Classifier must not require the SDK or an API key."""
    clf = Classifier()        # no client, no decide_fn
    assert clf.model == "claude-sonnet-4-6"
    # parsing helpers work with no network
    assert Classifier._parse_choice('{"choice": 1}', 3) == (1, True)
    assert Classifier._parse_choice('{"choice": null}', 3) == (None, True)
    assert Classifier._parse_choice('{"choice": 5}', 3) == (None, False)


def test_models_without_forced_tool_choice_still_answer_by_index_only():
    """claude-*-5-5 reject forced tool_choice and temperature: the classifier
    asks them to call the same tool with tool_choice auto. Only a tool call
    carrying a valid index counts — text never does (fails closed)."""
    from types import SimpleNamespace as NS
    from matcher.classify import Classifier

    class Client:
        def __init__(self, replies):
            self.replies, self.calls = list(replies), []
            self.messages = self

        def create(self, **kw):
            self.calls.append(kw)
            r = self.replies.pop(0)
            if isinstance(r, Exception):
                raise r
            return NS(content=r)

    cands = [NS(element="ShareCapital", standard_label="Share capital", data_type="",
                period_type="instant", balance="credit"),
             NS(element="Reserves", standard_label="Reserves", data_type="",
                period_type="instant", balance="credit")]
    refused = Exception('tool_choice: type "tool" and "any" are not supported')
    c = Classifier(client=Client([refused, [NS(type="tool_use", input={"choice": 1})],
                                  [NS(type="tool_use", input={"choice": 0})]]),
                   model="claude-x")
    assert c.classify("Reserves and surplus", cands).element == "Reserves"
    assert c.classify("Share capital", cands).element == "ShareCapital"
    calls = c._client.calls
    assert calls[1]["tool_choice"] == {"type": "auto"} and "temperature" not in calls[1]
    assert len(calls) == 3                      # remembered: no second refusal

    # text or a missing/out-of-range index never becomes a mapping
    c = Classifier(client=Client([refused, [NS(type="text", text='{"choice": 0}')],
                                  [NS(type="tool_use", input={"choice": 7})],
                                  [NS(type="tool_use", input={})]]),
                   model="claude-x", max_retries=2)
    r = c.classify("Share capital", cands)
    assert r.element is None and r.status == "parse_failed"


def test_matcher_model_is_a_setting(monkeypatch):
    from matcher.classify import Classifier, DEFAULT_MODEL
    monkeypatch.delenv("XBRL_MATCHER_MODEL", raising=False)
    assert Classifier().model == DEFAULT_MODEL
    monkeypatch.setenv("XBRL_MATCHER_MODEL", "claude-opus-4-6")
    assert Classifier().model == "claude-opus-4-6"
    assert Classifier(model="x").model == "x"
