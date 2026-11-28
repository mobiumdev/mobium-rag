"""Carry golden set v2 from Mobium f232d54 to 767cd14 (2026-11-26).

Run once from the repository root; it rewrites data/golden-v2-proposed.jsonl
in place. Each change says why: a premise the docs no longer hold, a fact
they changed, a concern Mobium has since fixed, or a question replaced to
keep the area's quotas while covering what Mobium gained.

    uv run python review/repin_v2.py
"""

import json
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "data" / "golden-v2-proposed.jsonl"
NOTE = " Re-pinned 2026-11-26 to 767cd14: "


def fact(text, *anchors):
    return {"fact": text, "anchors": [list(a) for a in anchors]}


REPLACE = {
    "g001": {
        "question": "How do I install Mobium's prebuilt release on my Mac, and why should I download it with curl rather than my browser?",
        "kind": "fact", "category": "how-to", "persona": "new-user",
        "gold": ["docs/quickstart/README.md#1-install-mobium"],
        "facts": [
            fact("Releases from v0.1.0-rc1 on carry one static mobium binary for macOS, Linux and Windows, on amd64 and arm64, needing nothing else.", ["v0.1.0-rc1"]),
            fact("Download the archive and SHA256SUMS, check it with shasum -a 256 -c, unpack it and move mobium onto PATH.", ["SHA256SUMS"]),
            fact("Use curl because the binaries are not notarized, and macOS blocks one a browser saved.", ["notarized"]),
        ],
        "new_since_pin": True, "verified_in": [".github/workflows/release.yml"], "nearest": [], "concern": "",
        "check": "Claude's reading: replaces a question whose premise, that there are no release binaries yet, is false since v0.1.0-rc1. "
                 "The release workflow builds the archives and SHA256SUMS. docs/SETUP.md#installing-a-release says the same in full, "
                 "with xattr for a browser download; it is a near-equal answer, so tick Also answers it if you want both as gold.",
    },
    "g018": {
        "question": "On the Android Automotive emulator, which Android user does Mobium act for when it clears my app's data or grants it a permission, and which of Mobium's drivers should I use on a car?",
        "kind": "multi", "category": "behavior", "persona": "test-author",
        "gold": ["README.md#platforms", "CHALLENGES#397"],
        "facts": [
            fact("Mobium acts for user 10, the driver, as the car's apps do, not user 0.", ["user 10"]),
            fact("It asks am get-current-user and, when that is not 0, passes --user to pm clear and pm grant or revoke, and reads that user's permissions back.", ["am get-current-user"]),
            fact("Use the default UiAutomator2 driver: the uiautomator driver reads only the app's window on a car.", ["reads only the app's window"]),
        ],
        "new_since_pin": True, "verified_in": ["internal/device/users.go:18"], "nearest": [], "concern": "",
        "check": "Claude's reading: new, Android Automotive since 2026-11-11 (mobium#337–#339). README gives user 10 and the driver limit; "
                 "CHALLENGES 397 gives how, and neither has both. users.go asks am get-current-user. It replaces the doctor-notes "
                 "question, whose answer that notes alone exit zero came from the code, not from its gold.",
    },
    "g020": {
        "question": "Mobium v0.1.0-rc1 is out. On what date will the final v0.1.0 be released?",
        "kind": "unanswerable", "category": "", "persona": "new-user",
        "gold": [], "facts": [],
        "new_since_pin": False, "verified_in": ["docs/RELEASE-CHECKLIST.md"],
        "nearest": ["docs/SETUP.md#installing-a-release", "docs/quickstart/README.md#1-install-mobium", "docs/ROADMAP.md#next"],
        "concern": "",
        "check": "Claude's reading: the old question asked when the first prebuilt release would come, and v0.1.0-rc1 has come. "
                 "The docs name v0.1.0 in the roadmap's release steps and the checklist, with no date anywhere. "
                 "A right answer says the docs give none.",
    },
    "g060": {
        "question": "What does one mobium check cost when it asks its default Claude model to judge a recording?",
        "kind": "unanswerable", "category": "", "persona": "test-author",
        "gold": [], "facts": [],
        "new_since_pin": True, "verified_in": ["internal/claim/anthropic.go:17"],
        "nearest": ["docs/guides/verifier.md#asking-a-model", "docs/guides/verifier.md#how-good-is-a-judge", "docs/ROADMAP.md#under-consideration"],
        "concern": "",
        "check": "Claude's reading: new, the verifier (mobium#281). The guide says a check with no --model asks claude-opus-5-5 and that each "
                 "check is a paid call, and gives no price; the code has none. ROADMAP's red-teaming entry gives \"$16 of Claude usage\" "
                 "for an A/B, a likely wrong answer. It replaces the per-test timeout question, which the docs answer since mobium#275 "
                 "(\"60 seconds unless set\"): that question found the gap.",
    },
    "g098": {
        "question": "Can I put Mobium into a read-only mode so my agent can look at the screen but never act on the device, and how is that different from trusting each tool's readOnlyHint?",
        "kind": "multi", "category": "support", "persona": "agent-builder",
        "gold": ["docs/guides/mcp.md#7-limiting-what-an-agent-can-do", "docs/guides/mcp.md#3-what-a-client-sees"],
        "facts": [
            fact("Yes: mobium mcp --read-only, or MOBIUM_READ_ONLY=1, set by whoever starts Mobium and never by a call; an acting call is refused as not_permitted before it reaches the device.", ["not_permitted"]),
            fact("readOnlyHint is true only for the tools that only read, so a harness relying on it allows those alone.", ["the 22 that only read"]),
            fact("Under --read-only, tools/list offers 36 of the 78, including tools such as app_alert that read unless told to act, and refuses only the acting form.", ["36 of the 78"]),
        ],
        "new_since_pin": True, "verified_in": ["internal/agent/policy.go:31", "internal/mobiumerr/mobiumerr.go:74"], "nearest": [],
        "concern": "docs/guides/mcp.md#3-what-a-client-sees says \"on 2026-10-24 it answers 75, still 19 read-only\" and then \"true for the 22 that only read\"; one of the two counts is stale.",
        "check": "Claude's reading: the answer flipped since f232d54, when the threat model listed a read-only mode as open. Section 7 "
                 "gives the mode, section 3 the hint; policy.go reads MOBIUM_READ_ONLY. The threat model's LLM06 row says the same in "
                 "brief and is a near miss.",
    },
}

PATCH = {
    "g007": lambda q: q.update(
        facts=[q["facts"][0], q["facts"][1],
               fact("What is left before Windows is declared supported is full emulator sweeps, which an 8 GB laptop cannot hold with Chrome open.", ["full emulator sweeps"])],
        concern="",
        check=q["check"] + NOTE + "the third fact now says what is left (WINDOWS.md, 2026-10-27); the quick start's table no longer contradicts it, so the concern is gone."),
    "g010": lambda q: q.update(
        kind="fact", gold=["docs/SHUTDOWN.md#2-simulators-then-emulators"],
        facts=[q["facts"][0], fact("On Windows the process is read with QueryFullProcessImageName, where Unix uses ps, and ended the same way.", ["QueryFullProcessImageName"])],
        concern="",
        check=q["check"] + NOTE + "SHUTDOWN.md now says Windows ends the process (fixed in mobium#275), so that section alone answers it: "
              "kind fact, CHALLENGES 360 dropped from gold. The area keeps four multi through g018."),
    "g011": lambda q: q.update(
        facts=[fact("With two devices ready, a call that names no device is refused, so each run names its device with --device; mobium boot starts each emulator on the next free port, and one started by hand must not be given -port.", ["next free port"]),
               q["facts"][1], q["facts"][2]],
        verified_in=q["verified_in"] + ["internal/device/boot.go:144"],
        check=q["check"] + NOTE + "SETUP now starts both with mobium boot and says not to pass -port (CHALLENGES 390), so the first fact's -port 5556 was wrong."),
    "g048": lambda q: q.update(
        concern="",
        check=q["check"] + NOTE + "the doc now says the attempt reported is kept, as run.go does (fixed in mobium#275), so the concern is gone."),
    "g086": lambda q: q.update(
        facts=[q["facts"][0],
               fact("MOBIUM_DRIVER_<NAME> overrides the path for one backend, for developing a driver without installing it; run mobium daemon stop after setting it, since a running daemon keeps the environment it started with.", ["MOBIUM_DRIVER_"], ["the environment it started with"]),
               q["facts"][2]],
        concern="",
        check=q["check"] + NOTE + "PROTOCOL.md now gives the daemon stop step (fixed in mobium#275), so it is in the second fact and the concern is gone."),
    "g095": lambda q: q.update(
        question="The MCP guide shows tools/list answering 71 tools, but mobium mcp lists 78 for me. Is my install wrong?",
        facts=[fact("No: the generated tool surface in API.md counts 78 tools today.", ["78"]), q["facts"][1]],
        concern="docs/guides/mcp.md still says \"on 2026-10-24 it answers 75\" (section 3) and \"The same 75 tools behind each\" (Which front door), "
                "where API.md and its own section 7 say 78. The 71 is dated, the 75s are not.",
        check=q["check"] + NOTE + "API.md counts 78 (app_recording, app_verdict and app_check since mobium#281); the question and first fact say 78."),
    "g069": lambda q: q["facts"][0].update(anchors=[["screen_reader on"]]) or q.update(
        check=q["check"] + NOTE + "\"iOS 27\" is now common in the corpus, so it is no longer an anchor; the fact still says it."),
}


def main() -> None:
    rows = [json.loads(line) for line in SRC.read_text().splitlines() if line.strip()]
    for q in rows:
        if q["id"] in REPLACE:
            new = dict(REPLACE[q["id"]], id=q["id"])
            q.clear()
            q.update({k: new[k] for k in ["id", "question", "kind", "category", "persona", "gold", "facts", "new_since_pin",
                                          "verified_in", "nearest", "concern", "check"] if k in new})
        elif q["id"] in PATCH:
            PATCH[q["id"]](q)
    SRC.write_text("".join(json.dumps(q, ensure_ascii=False) + "\n" for q in rows))
    print(f"{len(REPLACE)} replaced, {len(PATCH)} patched")


if __name__ == "__main__":
    main()
