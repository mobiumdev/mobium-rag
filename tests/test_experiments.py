from mobium_rag import experiments as X
from mobium_rag.corpus import MAX_CHARS
from mobium_rag.metrics import mrr, ndcg_at, recall_at


def q(i, kind):
    return {"id": f"g{i:03d}", "kind": kind, "gold": [] if kind == "unanswerable" else ["a#x"], "question": "?"}


def test_v2_splits_into_halves_with_the_same_mix():
    qs = [q(a * 20 + j + 1, "fact" if j < 14 else "multi" if j < 18 else "unanswerable") for a in range(5) for j in range(20)]
    dev, held = X.split_v2(qs)
    assert len(dev) == len(held) == 50 and not {x["id"] for x in dev} & {x["id"] for x in held}
    for half in (dev, held):
        assert [sum(x["kind"] == k for x in half) for k in ("fact", "multi", "unanswerable")] == [35, 10, 5]


def test_one_new_bullet_moves_no_other_structural_part():
    items = [f"- **Entry {i}.** " + "words " * 60 for i in range(12)]
    before = "\n".join(items)
    after = "\n".join(items[:3] + ["- **New entry.** " + "words " * 60] + items[3:])
    assert len(before) > MAX_CHARS
    a, b = X._structural_parts(before), X._structural_parts(after)
    assert len(set(b) - set(a)) == 1


def test_five_distinct_sections_cannot_lower_a_metric():
    gold = ["s#2"]
    reranked = ["s#1~1", "s#1~2", "s#1~3", "s#1~4", "s#1~5", "s#2"]
    plain = X.ranked(X.Config("x", rerank_text="none"), None, "?", reranked)
    distinct = X.ranked(X.Config("x", rerank_text="none", by_section=True), None, "?", reranked)
    for f in (lambda r: recall_at(r, gold, 5), lambda r: mrr(r, gold), lambda r: ndcg_at(r, gold, 5)):
        assert f(distinct) >= f(plain)
    assert recall_at(plain, gold, 5) == 0 and recall_at(distinct, gold, 5) == 1


def test_bm25_finds_the_rare_word_and_keeps_identifiers_whole():
    assert "app_tap" in X.tokens("Call app_tap, then v0.1.0") and "v0.1.0" in X.tokens("v0.1.0")
    bm = X.BM25(["the device and the app", "Windows support for the device", "the app on the device"])
    assert bm.top("does it run on windows", 3)[0] == 1


def test_rank_fusion_puts_what_both_lists_have_first():
    assert X.rrf([5, 1], [1, 7])[0] == 1
    assert X.rrf([0, 1], [1, 0]) == [0, 1]  # a tie goes to the lower index: deterministic


def test_the_platform_class_is_matched_by_wording():
    assert X.PLATFORM_Q.search("Does Mobium run on KaiOS phones?")
    assert X.PLATFORM_Q.search("Can I run Mobium tests on Sauce Labs?")
    assert not X.PLATFORM_Q.search("Why does Mobium read a field back after typing?")
