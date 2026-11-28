import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "review"))
import apply_v2  # noqa: E402
from apply_v2 import apply, load_decisions  # noqa: E402

FACT = {"id": "g001", "question": "How do I install it?", "kind": "fact", "category": "how-to", "persona": "new-user",
        "gold": ["docs/SETUP.md#installing-a-release"], "facts": [{"fact": "Check SHA256SUMS.", "anchors": [["SHA256SUMS"]]}],
        "new_since_pin": True, "verified_in": ["x.go"], "nearest": [], "concern": "", "check": "Claude's reading: ..."}
NONE = {"id": "g020", "question": "When is v0.1.0?", "kind": "unanswerable", "category": "", "persona": "new-user",
        "gold": [], "facts": [], "new_since_pin": False, "verified_in": ["y.md"], "nearest": ["docs/ROADMAP.md#next"],
        "concern": "", "check": "Claude's reading: ..."}


def test_approved_is_kept_and_the_drafters_fields_are_not():
    rows, report = apply([FACT], {"g001": {"decision": "approve", "also": [], "note": ""}})
    assert report["approve"] == ["g001"]
    r = rows[0]
    assert r["status"] == "reviewed" and r["facts"] == FACT["facts"]
    assert "check" not in r and "concern" not in r and r["new_since_pin"] is True


def test_an_edit_takes_the_wording_the_ticked_gold_and_the_fact_lines_with_anchors():
    d = {"decision": "edit", "question": "  How do I install the release?  ", "also": ["docs/quickstart/README.md#1-install-mobium"],
         "facts": ["Check the archive against SHA256SUMS. ⟦SHA256SUMS / checksum ; shasum⟧", "", "Use curl."]}
    rows, _ = apply([FACT], {"g001": d})
    r = rows[0]
    assert r["question"] == "How do I install the release?"
    assert r["gold"] == ["docs/SETUP.md#installing-a-release", "docs/quickstart/README.md#1-install-mobium"]
    assert r["facts"] == [{"fact": "Check the archive against SHA256SUMS.", "anchors": [["SHA256SUMS", "checksum"], ["shasum"]]},
                          {"fact": "Use curl.", "anchors": []}]


def test_rejected_and_undecided_stay_out_and_are_counted():
    rows, report = apply([FACT, NONE], {"g001": {"decision": "reject", "note": "a duplicate of g002"}})
    assert rows == [] and report["reject"] == ["g001"] and report["undecided"] == ["g020"]
    assert report["notes"] == {"g001": "a duplicate of g002"}


def test_a_decision_cleared_on_the_page_is_undecided():
    _, report = apply([FACT], {"g001": {"decision": None, "also": []}})
    assert report["undecided"] == ["g001"]


def test_an_unknown_decision_is_refused():
    with pytest.raises(SystemExit, match="not approve, edit or reject"):
        apply([FACT], {"g001": {"decision": "maybe"}})


def test_an_unanswerable_given_gold_is_refused_unless_its_kind_changes(monkeypatch):
    d = {"g020": {"decision": "approve", "also": ["docs/ROADMAP.md#next"]}}
    with pytest.raises(SystemExit, match="unanswerable with gold"):
        apply([NONE], d)
    monkeypatch.setitem(apply_v2.KIND, "g020", "fact")
    rows, _ = apply([NONE], d)
    assert rows[0]["kind"] == "fact" and rows[0]["gold"] == ["docs/ROADMAP.md#next"]


def test_the_tables_drop_gold_and_record_what_was_found(monkeypatch):
    monkeypatch.setitem(apply_v2.DROP, "g001", ["docs/SETUP.md#installing-a-release"])
    monkeypatch.setitem(apply_v2.FOUND, "g001", ["mobium#275"])
    rows, _ = apply([FACT], {"g001": {"decision": "approve", "also": ["docs/quickstart/README.md#1-install-mobium"]}})
    assert rows[0]["gold"] == ["docs/quickstart/README.md#1-install-mobium"] and rows[0]["found"] == ["mobium#275"]


def test_decisions_load_from_an_export_directory_or_one_file(tmp_path):
    (tmp_path / "reviews").mkdir()
    (tmp_path / "reviews" / "g001.json").write_text(json.dumps({"decision": "approve"}))
    assert load_decisions(tmp_path / "reviews") == {"g001": {"decision": "approve"}}
    one = tmp_path / "d.json"
    one.write_text(json.dumps({"g001": {"decision": "reject"}}))
    assert load_decisions(one) == {"g001": {"decision": "reject"}}
