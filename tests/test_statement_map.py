"""Whole-statement matcher (matcher/statement_map.py) — offline, via decide_fn.
Element names come from data/taxonomy.db, never typed here (CLAUDE.md rule 2)."""

import json
import inspect
import logging
from dataclasses import fields
from types import SimpleNamespace

import pytest

from matcher import statement_map as sm
from matcher.statement_map import StatementRow, map_statement


@pytest.fixture(scope="module")
def cands(db):
    """Five real monetary elements, handed over unsorted."""
    names = [r[0] for r in db.con.execute(
        "SELECT name FROM elements WHERE balance IS NOT NULL AND abstract=0 "
        "ORDER BY name LIMIT 5")]
    assert len(names) == 5
    return names[::-1]


ROWS = [StatementRow(10, "Share capital", "Shareholders' funds", "liabilities"),
        StatementRow(11, "Reserves and surplus", "Shareholders' funds", "liabilities"),
        StatementRow(12, "Trade receivables", "Current assets", "assets"),
        StatementRow(13, "Total")]


def run(db, cands, answer, rows=ROWS, **kw):
    return map_statement(db, "BS", "Balance Sheet", rows, cands,
                         decide_fn=lambda prompt: answer, **kw)


def pick(*pairs):
    return {"choices": [{"row": r, "choice": c} for r, c in pairs]}


def test_happy_path_maps_index_to_sorted_candidate(db, cands):
    order = sorted(cands)
    res = run(db, cands, pick((0, 0), (1, 4), (2, 2), (3, None)))
    assert res.status == "ok" and res.error is None
    assert res.choices == {10: order[0], 11: order[4], 12: order[2], 13: None}
    assert res.model == sm.STATEMENT_MODEL


def test_json_string_answer_is_accepted(db, cands):
    res = run(db, cands, json.dumps(pick((0, 1))))
    assert res.status == "ok" and res.choices[10] == sorted(cands)[1]


@pytest.mark.parametrize("bad", [5, -1, 99, True, False, "1", 1.0, [1], {"i": 1}])
def test_invalid_index_fails_closed(db, cands, bad):
    res = run(db, cands, pick((0, bad), (1, 1)))
    assert res.status == "ok"
    assert res.choices[10] is None                  # the bad row only
    assert res.choices[11] == sorted(cands)[1]


def test_element_name_as_text_never_becomes_a_choice(db, cands):
    name = sorted(cands)[2]
    res = run(db, cands, {"choices": [{"row": 0, "choice": name},
                                      {"row": 1, "element": name}]})
    assert res.choices[10] is None and res.choices[11] is None


def test_unknown_rows_ignored_and_omitted_rows_none(db, cands):
    res = run(db, cands, pick((99, 0), (-1, 0), (True, 0), ("0", 0), (2, 3)))
    assert res.status == "ok"
    assert res.choices == {10: None, 11: None, 12: sorted(cands)[3], 13: None}


def test_conflicting_duplicate_answers_fail_closed(db, cands):
    res = run(db, cands, pick((0, 1), (0, 2), (1, 3), (1, 3), (2, 0), (2, None),
                              (3, 1), (3, 2), (3, 2)))
    assert res.choices == {10: None, 11: sorted(cands)[3], 12: None, 13: None}


def test_empty_rows_and_empty_candidates(db, cands):
    called = []
    spy = lambda prompt: called.append(prompt)
    assert map_statement(db, "BS", "Balance Sheet", [], cands,
                         decide_fn=spy).status == "no_rows"
    res = map_statement(db, "BS", "Balance Sheet", ROWS, [], decide_fn=spy)
    assert res.status == "no_candidates"
    assert res.choices == {10: None, 11: None, 12: None, 13: None}
    assert not called


def test_candidate_not_in_taxonomy_is_dropped(db, cands):
    res = run(db, ["NotAnElementInTheTaxonomyAtAll"], pick((0, 0)))
    assert res.status == "no_candidates"
    res = run(db, cands + ["NotAnElementInTheTaxonomyAtAll"], pick((0, 5)))
    assert res.choices[10] is None                  # still only five to choose


@pytest.mark.parametrize("answer", [None, "not json", [], {"choices": "0"}, {}])
def test_malformed_answer_is_failed_not_raised(db, cands, answer):
    res = run(db, cands, answer)
    assert res.status == "failed" and res.error
    assert set(res.choices.values()) == {None}


def test_decide_fn_raising_is_failed_and_logged_once(db, cands, caplog):
    def boom(prompt):
        raise RuntimeError("upstream down")
    with caplog.at_level(logging.WARNING, logger=sm.__name__):
        res = map_statement(db, "BS", "Balance Sheet", ROWS, cands, decide_fn=boom)
    assert res.status == "failed" and "RuntimeError" in res.error
    assert set(res.choices.values()) == {None}
    assert len(caplog.records) == 1


def test_prompt_carries_labels_only(db, cands):
    seen = []
    map_statement(db, "BS", "Balance Sheet", ROWS, cands,
                  decide_fn=lambda p: seen.append(p) or pick())
    prompt = seen[0]
    assert "Statement: Balance Sheet" in prompt
    assert "row 0: [liabilities] under 'Shareholders' funds' — Share capital" in prompt
    assert "row 3: Total" in prompt
    for i, name in enumerate(sorted(cands)):
        assert f"[{i}] {name} — " in prompt
    # caller's row ids are not in the prompt, and there is nowhere to pass a
    # figure, a company name or a CIN: the row and the call take labels only
    assert not any(str(r.index) in prompt.split("Rows")[1] for r in ROWS)
    assert [f.name for f in fields(StatementRow)] == ["index", "label", "heading", "side"]
    assert list(inspect.signature(map_statement).parameters) == [
        "db", "section", "title", "rows", "candidates", "model", "client", "decide_fn"]


def test_prompt_hash_is_stable_and_tracks_model(db, cands):
    a = run(db, cands, pick((0, 0)))
    b = run(db, list(reversed(cands)) + cands[:2], pick())   # order/dupes don't matter
    c = run(db, cands, pick(), model="another-model")
    assert a.prompt_hash == b.prompt_hash and len(a.prompt_hash) == 64
    assert c.prompt_hash != a.prompt_hash and c.model == "another-model"


def test_model_env_override(db, cands, monkeypatch):
    monkeypatch.setenv("XBRL_MATCHER_MODEL", "env-model")
    assert run(db, cands, pick()).model == "env-model"
    assert run(db, cands, pick(), model="arg-model").model == "arg-model"


# ---- the API path, with an injected fake client (no network) --------------
class FakeClient:
    def __init__(self, content=None, stop_reason="tool_use", error=None):
        self.calls, self._error = [], error
        self._msg = SimpleNamespace(content=content or [], stop_reason=stop_reason)
        self.messages = SimpleNamespace(create=self._create)

    def _create(self, **kw):
        self.calls.append(kw)
        if self._error:
            raise self._error
        return self._msg


def tool_use(answer):
    return SimpleNamespace(type="tool_use", name="map_rows", input=answer)


def test_api_call_shape_and_merged_tool_calls(db, cands):
    client = FakeClient([SimpleNamespace(type="text", text=sorted(cands)[4]),
                         tool_use(pick((0, 1))), tool_use(pick((1, 2)))])
    res = map_statement(db, "BS", "Balance Sheet", ROWS, cands, client=client)
    assert res.status == "ok"
    assert res.choices == {10: sorted(cands)[1], 11: sorted(cands)[2], 12: None, 13: None}
    (call,) = client.calls
    assert call["tool_choice"] == {"type": "auto"} and "temperature" not in call
    assert call["model"] == sm.STATEMENT_MODEL and call["tools"][0]["name"] == "map_rows"
    assert set(call["tools"][0]["input_schema"]["properties"]) == {"choices"}


@pytest.mark.parametrize("client", [
    FakeClient([SimpleNamespace(type="text", text="row 0 is candidate 1")]),
    FakeClient([tool_use(pick((0, 1)))], stop_reason="max_tokens"),
    FakeClient(error=TimeoutError("timed out")),
])
def test_api_failures_fail_closed(db, cands, client):
    res = map_statement(db, "BS", "Balance Sheet", ROWS, cands, client=client)
    assert res.status == "failed" and res.error
    assert set(res.choices.values()) == {None}


def test_a_figure_written_inside_a_caption_is_masked(db, cands):
    """Review of 10 Nov: captions go to the model verbatim, and a caption can
    carry a figure ('1,00,000 equity shares of Rs. 10 each'). Rule 5: it is
    masked before the prompt leaves; short references (Note 12) stay."""
    seen = []
    rows = [StatementRow(0, "1,00,000 equity shares of Rs. 10 each",
                         heading="Issued capital 2500000"),
            StatementRow(1, "Trade payables (Note 12)")]
    map_statement(db, "BS", "Balance Sheet", rows, cands,
                  decide_fn=lambda p: seen.append(p) or {"choices": []})
    body = seen[0].split("Rows (in statement order):")[1]
    assert "1,00,000" not in body and "2500000" not in body
    assert "# equity shares of Rs. 10 each" in body and "Note 12" in body
