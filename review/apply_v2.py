"""Apply the golden v2 review's decisions to data/golden-v2.jsonl.

The decisions are the v2 review page's `reviews` collection, exported with
ArtifactData: either a directory of one JSON file per question
(`review/decisions-v2/reviews/g001.json`, what `out_dir` writes) or one
JSON object keyed by id (`review/decisions-v2.json`). Each holds
`decision` (approve, edit, reject or null), `question` (the edited
wording), `also` (gold sections ticked), `facts` (the fact lines as the
reviewer left them, anchors in ⟦ ⟧) and `note`.

A note's instructions ("DROP …", "ADD …", "kind fact") are copied by hand
into the tables below, so every change is read here rather than parsed out
of prose; every note is printed on each run so none is missed.

The 82 in data/golden.jsonl keep the gate: this writes the reviewed v2 set
beside them, and adopting it is a separate decision (PLAN.md, Phase 6b).
An undecided question stays out and is counted. Every applied question is
held to the specification's rules for one question (check_golden_v2.py);
the set's quotas are reported, not enforced, since a rejection lowers them.

    uv run python review/apply_v2.py [decisions] [--commit 767cd14]
"""

import json
import sys
from pathlib import Path

from build_review_v2 import parse_fact_line
from check_golden_v2 import PIN, problems

ROOT = Path(__file__).resolve().parent.parent
PROPOSED = ROOT / "data" / "golden-v2-proposed.jsonl"
GOLDEN = ROOT / "data" / "golden-v2.jsonl"
DECISIONS = [ROOT / "review" / "decisions-v2" / "reviews", ROOT / "review" / "decisions-v2.json"]

# From the notes, word for word in effect.
DROP: dict[str, list[str]] = {}    # gold sections the reviewer dropped
KIND: dict[str, str] = {}          # a kind the reviewer changed
FOUND: dict[str, list[str]] = {}   # defects in Mobium a question's review found: "CHALLENGES 362", "mobium#275"

KEEP = ("id", "question", "kind", "category", "persona", "gold", "facts", "nearest", "new_since_pin")


def load_decisions(src: Path) -> dict[str, dict]:
    if src.is_dir():
        return {p.stem: json.loads(p.read_text()) for p in sorted(src.glob("*.json"))}
    return json.loads(src.read_text())


def apply(proposed: list[dict], decisions: dict[str, dict]) -> tuple[list[dict], dict]:
    """The reviewed set, and what happened to every question."""
    rows, report = [], {"approve": [], "edit": [], "reject": [], "undecided": [], "notes": {}}
    for p in proposed:
        d = decisions.get(p["id"]) or {}
        verdict = d.get("decision")
        if (d.get("note") or "").strip():
            report["notes"][p["id"]] = d["note"].strip()
        if verdict is None:
            report["undecided"].append(p["id"])
            continue
        if verdict not in ("approve", "edit", "reject"):
            raise SystemExit(f"{p['id']}: decision {verdict!r} is not approve, edit or reject")
        report[verdict].append(p["id"])
        if verdict == "reject":
            continue
        r = {k: p[k] for k in KEEP if k in p}
        if verdict == "edit" and (d.get("question") or "").strip():
            r["question"] = d["question"].strip()
        r["kind"] = KIND.get(p["id"], r["kind"])
        gold = [g for g in r["gold"] if g not in DROP.get(p["id"], [])]
        r["gold"] = gold + [g for g in d.get("also") or [] if g not in gold]
        if d.get("facts"):
            r["facts"] = [parse_fact_line(line) for line in d["facts"] if line.strip()]
        if r["kind"] == "unanswerable" and (r["gold"] or r["facts"]):
            raise SystemExit(f"{p['id']}: unanswerable with gold {r['gold']} — change its kind in KIND or drop the gold")
        r["verified_in"] = p.get("verified_in", [])
        if p["id"] in FOUND:
            r["found"] = FOUND[p["id"]]
        r["status"] = "reviewed"
        rows.append(r)
    return rows, report


def main(argv: list[str]) -> int:
    import check_golden_v2
    from mobium_rag import corpus
    from mobium_rag.checks import rarity

    commit = PIN
    if "--commit" in argv:
        k = argv.index("--commit")
        commit, argv = argv[k + 1], argv[:k] + argv[k + 2:]
    src = Path(argv[0]) if argv else next((s for s in DECISIONS if s.exists()), None)
    if src is None:
        raise SystemExit("no decisions: export the page's `reviews` collection to review/decisions-v2/ first")
    proposed = [json.loads(line) for line in PROPOSED.read_text().splitlines() if line.strip()]
    rows, report = apply(proposed, load_decisions(src))

    check_golden_v2.PIN = commit
    passages = corpus.build(commit)
    sections: dict[str, str] = {}
    for p in passages:
        sid = corpus.section_of(p.id)
        sections[sid] = sections.get(sid, "") + "\n" + p.text
    found = problems(rows, sections, rarity([p.text for p in passages]))
    ids = {r["id"] for r in rows}
    own = [f for f in found if f.split(":")[0] in ids]
    if own:
        print("\n".join(own))
        print(f"{len(own)} problems in reviewed questions: fix them in the review, or in the tables here")
        return 1
    GOLDEN.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    print(f"{len(rows)} reviewed into {GOLDEN.relative_to(ROOT)} at {commit}: {len(report['approve'])} approved, "
          f"{len(report['edit'])} edited, {len(report['reject'])} rejected, {len(report['undecided'])} undecided")
    for line in (f for f in found if f.split(":")[0] not in ids):
        print(f"  quota: {line}")
    for i, note in report["notes"].items():
        print(f"  note {i}: {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
