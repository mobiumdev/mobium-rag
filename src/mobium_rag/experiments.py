"""Retrieval experiments: one change at a time, measured on questions the
gate does not see, against the two-stage retriever the gate runs.

The 82 questions in data/golden.jsonl gate CI, so tuning on them would fit
the gate rather than the docs. Experiments are chosen on half of golden set
v2 (`dev`) and confirmed on the other half (`held-out`), at v2's own pin;
the gate's questions are run last, as a confirmation. Each change is
compared with the baseline question by question, bootstrapped, and counts
only if its 95% interval excludes zero (PLAN.md, "The rule the evaluation
is built on").

Everything is deterministic: pinned models, pinned corpora, exact search,
and BM25 with its textbook constants, never tuned. Embeddings and reranker
scores are cached by the text they were computed from, under data/index/.

    uv run python -m mobium_rag.experiments      # data/retrieval-experiments.md
"""

from __future__ import annotations

import hashlib
import json
import math
import random
import re
import subprocess
import time
from collections import Counter
from dataclasses import dataclass
from statistics import mean

import numpy as np

from . import corpus
from .evaluate import RRF_K, boot_diff
from .metrics import mrr, ndcg_at, recall_at, sections
from .retrieve import EMBED, QUERY_PREFIX, RERANK, RERANK_BGE, embedder, reranker

K = 5
V2 = corpus.ROOT / "data" / "golden-v2-proposed.jsonl"
# v2's questions were written and re-pinned at this commit (review/check_golden_v2.py).
V2_PIN = "767cd14"
# The nearest commits to each pin that changed the docs: the robustness check
# runs each set again there.
NEIGHBOR = {"767cd14": "0d5eaea", "7b590a4": "532898d"}
CACHE = corpus.ROOT / "data" / "index" / "experiments"
OUT = corpus.ROOT / "data" / "retrieval-experiments.md"
# Okapi BM25's usual constants. Not tuned: tuning them would be fitting.
BM25_K1, BM25_B = 1.2, 0.75
# A "does Mobium run on X / work with X / connect to X" question: the class the
# gate misses. Matched on wording, so the class is fixed before any result.
PLATFORM_Q = re.compile(r"^(does|can|will) mobium (run|support|work|automate|drive)|^can i (run|use) mobium|"
                        r"^how do i (drive|connect mobium)|^can mobium (automate|run|drive)", re.I)


# --- questions ------------------------------------------------------------

def load(path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def split_v2(qs: list[dict], seed: int = 0) -> tuple[list[dict], list[dict]]:
    """Two halves of v2, stratified by area (20 ids each) and kind, so each
    half has the same mix: per area 7 facts, 2 multi, 1 unanswerable."""
    rng = random.Random(seed)
    dev, held = [], []
    strata: dict[tuple[int, str], list[dict]] = {}
    for q in qs:
        strata.setdefault(((int(q["id"][1:]) - 1) // 20, q["kind"]), []).append(q)
    for key in sorted(strata):
        group = sorted(strata[key], key=lambda q: q["id"])
        rng.shuffle(group)
        dev += group[: len(group) // 2]
        held += group[len(group) // 2:]
    return sorted(dev, key=lambda q: q["id"]), sorted(held, key=lambda q: q["id"])


# --- chunking -------------------------------------------------------------

@dataclass(frozen=True)
class Chunk:
    id: str
    path: str
    trail: tuple[str, ...]   # the headings above this one, outermost first
    heading: str
    body: str

    @property
    def text(self) -> str:
        """As corpus.split writes it: the heading, then the piece."""
        return f"{self.heading}\n\n{self.body}" if self.heading else self.body

    @property
    def header(self) -> str:
        """The file and the heading path: `README.md > Mobium > Drivers for other platforms`."""
        return " > ".join([self.path, *self.trail, *([self.heading] if self.heading else [])])


def _units(text: str) -> list[str]:
    """A section's structural units: paragraphs, and inside a paragraph each
    top-level list item or #### heading with what follows it."""
    out: list[str] = []
    for para in re.split(r"\n\s*\n", text):
        cur: list[str] = []
        for line in para.splitlines():
            if cur and re.match(r"^([-*] |\d+\. |#{4,6} )", line):
                out.append("\n".join(cur))
                cur = []
            cur.append(line)
        if cur:
            out.append("\n".join(cur))
    return [u for u in out if u.strip()]


def _structural_parts(text: str) -> list[str]:
    """One part per structural unit, so an edit to one moves no other part's
    boundary; short units join the one before while it stays short, and a
    unit too long for one part falls back to corpus._parts."""
    if len(text) <= corpus.MAX_CHARS:
        return [text]
    parts: list[str] = []
    for u in _units(text):
        if len(u) > corpus.MAX_CHARS:
            parts += corpus._parts(u)
        elif parts and len(parts[-1]) + len(u) < 400:
            parts[-1] += "\n\n" + u
        else:
            parts.append(u)
    return parts


def chunk(commit: str, structural: bool = False) -> list[Chunk]:
    """The corpus at commit, as corpus.build cuts it, each passage with its
    heading path; `structural` cuts a long section at its units instead of
    packing paragraphs to a size. Ids follow corpus.build's, so a gold label
    names the same section either way."""
    files = [f for f in corpus._git("ls-tree", "-r", "--name-only", commit).splitlines()
             if f.endswith(".md") and not corpus.EXCLUDE.match(f)]
    out: list[Chunk] = []
    for f in sorted(files):
        md = corpus._git("show", f"{commit}:{f}")
        is_ch = corpus.is_log(f)
        secs: list[tuple[int, str, list[str]]] = [(0, "", [])]
        in_code = False
        for line in md.splitlines():
            if line.startswith("```"):
                in_code = not in_code
            m = None if in_code else re.match(r"^(#{1,3}) ", line)
            if m:
                secs.append((len(m.group(1)), line.lstrip("#").strip(), []))
            else:
                secs[-1][2].append(line)
        stem = "CHALLENGES" if f == "docs/CHALLENGES.md" else f
        seen: dict[str, int] = {}
        stack: list[tuple[int, str]] = []
        for level, heading, lines in secs:
            while stack and stack[-1][0] >= level:
                stack.pop()
            trail = tuple(h for _, h in stack)
            if level:
                stack.append((level, heading))
            body = "\n".join(lines).strip()
            if not body:
                continue
            m = re.match(r"^(\d+)\. ", heading) if is_ch else None
            key = m.group(1) if m else (corpus.slug(heading) or "top")
            seen[key] = seen.get(key, 0) + 1
            if seen[key] > 1:
                key = f"{key}-{seen[key]}"
            pieces = _structural_parts(body) if structural else corpus._parts(body)
            for i, piece in enumerate(pieces):
                out.append(Chunk(f"{'CHALLENGES' if m else stem}#{key}" + (f"~{i + 1}" if len(pieces) > 1 else ""), f, trail, heading, piece))
    return out


# --- caches ---------------------------------------------------------------

def _h(*parts: str) -> str:
    return hashlib.sha256("\x00".join(parts).encode()).hexdigest()


class Cache:
    """Embeddings and reranker scores by the text they were computed from."""

    def __init__(self):
        CACHE.mkdir(parents=True, exist_ok=True)
        self.vec_path, self.score_path = CACHE / "vectors.npz", CACHE / "scores.json"
        self.vecs: dict[str, np.ndarray] = dict(np.load(self.vec_path)) if self.vec_path.exists() else {}
        self.scores: dict[str, float] = json.loads(self.score_path.read_text()) if self.score_path.exists() else {}

    def embed(self, texts: list[str]) -> np.ndarray:
        keys = [_h(EMBED[1], t) for t in texts]
        todo = sorted({(k, t) for k, t in zip(keys, texts) if k not in self.vecs})
        if todo:
            vs = embedder().encode([t for _, t in todo], normalize_embeddings=True, batch_size=32)
            self.vecs |= {k: v for (k, _), v in zip(todo, vs)}
        return np.stack([self.vecs[k] for k in keys])

    def rerank(self, model: tuple[str, str], question: str, texts: list[str]) -> list[float]:
        keys = [_h(model[1], question, t) for t in texts]
        todo = [(k, t) for k, t in zip(keys, texts) if k not in self.scores]
        if todo:
            got = reranker(model).predict([(question, t) for _, t in todo])
            self.scores |= {k: float(s) for (k, _), s in zip(todo, got)}
        return [self.scores[k] for k in keys]

    def save(self) -> None:
        np.savez(self.vec_path, **self.vecs)
        self.score_path.write_text(json.dumps(self.scores))


# --- first stages ---------------------------------------------------------

TOKEN = re.compile(r"[a-z0-9]+(?:[_.][a-z0-9]+)*")


def tokens(text: str) -> list[str]:
    """Lowercased words; app_tap, v0.1.0 and SHA256SUMS stay whole."""
    return TOKEN.findall(text.lower())


class BM25:
    def __init__(self, docs: list[str]):
        self.docs = [Counter(tokens(d)) for d in docs]
        self.lens = [sum(d.values()) for d in self.docs]
        self.avg = mean(self.lens)
        df = Counter(t for d in self.docs for t in d)
        n = len(docs)
        self.idf = {t: math.log(1 + (n - c + 0.5) / (c + 0.5)) for t, c in df.items()}

    def top(self, query: str, k: int) -> list[int]:
        q = set(tokens(query))
        s = np.zeros(len(self.docs))
        for i, (d, ln) in enumerate(zip(self.docs, self.lens)):
            for t in q & d.keys():
                f = d[t]
                s[i] += self.idf[t] * f * (BM25_K1 + 1) / (f + BM25_K1 * (1 - BM25_B + BM25_B * ln / self.avg))
        order = sorted(range(len(s)), key=lambda i: (-s[i], i))
        return [i for i in order[:k] if s[i] > 0]


def rrf(*rankings: list[int], k: int = RRF_K) -> list[int]:
    score: dict[int, float] = {}
    for r in rankings:
        for rank, i in enumerate(r):
            score[i] = score.get(i, 0) + 1 / (k + rank + 1)
    return sorted(score, key=lambda i: (-score[i], i))


# --- a configuration, run -------------------------------------------------

@dataclass(frozen=True)
class Config:
    name: str
    first: str = "dense"          # dense | bm25 | hybrid
    pool: int = 20                # candidates handed to the reranker
    embed_header: bool = False    # the heading path in front of the text the bi-encoder reads
    rerank_text: str = "path"     # path (as today) | header | plain | none
    reranker: tuple[str, str] = RERANK
    by_section: bool = False      # the reranker's best part stands for its section: 5 distinct sections
    structural: bool = False      # chunk long sections at their units


BASELINE = Config("two-stage (baseline)")


class Corpus:
    def __init__(self, commit: str, structural: bool, cache: Cache):
        self.chunks = chunk(commit, structural)
        self.ids = [c.id for c in self.chunks]
        self.cache = cache
        self._vecs: dict[bool, np.ndarray] = {}
        self._bm25: BM25 | None = None

    def vecs(self, header: bool) -> np.ndarray:
        if header not in self._vecs:
            self._vecs[header] = self.cache.embed([f"{c.header}\n\n{c.body}" if header else c.text for c in self.chunks])
        return self._vecs[header]

    def bm25(self) -> BM25:
        if self._bm25 is None:
            self._bm25 = BM25([f"{c.header}\n{c.body}" for c in self.chunks])
        return self._bm25


def candidates(cfg: Config, corp: Corpus, qvec: np.ndarray, question: str, n: int) -> list[str]:
    def dense(k: int) -> list[int]:
        sims = corp.vecs(cfg.embed_header) @ qvec
        return [int(i) for i in np.argsort(-sims, kind="stable")[:k]]
    if cfg.first == "dense":
        idx = dense(n)
    elif cfg.first == "bm25":
        idx = corp.bm25().top(question, n)
    else:
        idx = rrf(dense(100), corp.bm25().top(question, 100))[:n]
    return [corp.ids[i] for i in idx]


def ranked(cfg: Config, corp: Corpus, question: str, cands: list[str]) -> list[str]:
    if cfg.rerank_text == "none":
        out = cands
    else:
        by = {c.id: c for c in corp.chunks}
        text = {"path": lambda c: f"{c.path}\n{c.text}", "header": lambda c: f"{c.header}\n{c.body}",
                "plain": lambda c: c.text}[cfg.rerank_text]
        s = corp.cache.rerank(cfg.reranker, question, [text(by[c]) for c in cands])
        out = [c for _, c in sorted(zip(s, cands), key=lambda x: -x[0])]
    if cfg.by_section:
        keep, seen = [], set()
        for c in out:
            if corpus.section_of(c) not in seen:
                seen.add(corpus.section_of(c))
                keep.append(c)
        out = keep
    return out[:K]


def score(r: list[str], gold: list[str]) -> dict[str, float]:
    return {"recall@5": recall_at(r, gold, K), "mrr": mrr(r, gold), "ndcg@5": ndcg_at(r, gold, K)}


def ceiling(cands: list[str], gold: list[str]) -> list[str]:
    g = [c for c in cands if corpus.section_of(c) in gold]
    return g + [c for c in cands if c not in g]


def run(cfg: Config, qs: list[dict], commit: str, cache: Cache, corpora: dict) -> dict:
    """Per question: the three metrics, first-stage recall at 20/50/100, the
    ceiling of the pool, and seconds spent."""
    key = (commit, cfg.structural)
    if key not in corpora:
        corpora[key] = Corpus(commit, cfg.structural, cache)
    corp = corpora[key]
    present = {corpus.section_of(i) for i in corp.ids}
    out: dict[str, dict] = {}
    qvecs = cache.embed([QUERY_PREFIX + q["question"] for q in qs])
    corp.vecs(cfg.embed_header)
    for q, qv in zip(qs, qvecs):
        gold = [g for g in q["gold"] if g in present]
        if not gold:
            continue
        t0 = time.perf_counter()
        wide = candidates(cfg, corp, qv, q["question"], 100)
        pool = wide[: cfg.pool]
        r = ranked(cfg, corp, q["question"], pool)
        dt = time.perf_counter() - t0
        row = score(r, gold)
        row |= {f"first@{n}": recall_at(wide[:n], gold, 10**6) for n in (20, 50, 100)}
        row["ceiling@5"] = recall_at(ceiling(pool, gold), gold, K)
        row["seconds"] = dt
        row["missing_gold"] = len(q["gold"]) - len(gold)
        row["top"] = sections(r)[:3]
        out[q["id"]] = row
    return out


# --- the report -----------------------------------------------------------

METRICS = ("recall@5", "mrr", "ndcg@5")


def table(results: dict[str, dict], base: str, ids: list[str]) -> list[str]:
    L = ["| Configuration | recall@5 | MRR | nDCG@5 | first@20 | first@50 | first@100 | ceiling@5 | "
         "Δ recall@5 (95%) | Δ MRR (95%) | Δ nDCG@5 (95%) |",
         "|---|" + "---|" * 10]
    for name, res in results.items():
        m = {k: mean(res[i][k] for i in ids) for k in (*METRICS, "first@20", "first@50", "first@100", "ceiling@5")}
        cells = [f"{m[k]:.3f}" for k in (*METRICS, "first@20", "first@50", "first@100", "ceiling@5")]
        for k in METRICS:
            if name == base:
                cells.append("—")
                continue
            d, lo, hi = boot_diff([results[base][i][k] for i in ids], [res[i][k] for i in ids])
            mark = " **✓**" if lo > 0 else (" **✗**" if hi < 0 else "")
            cells.append(f"{d:+.3f} ({lo:+.3f} to {hi:+.3f}){mark}")
        L.append(f"| {name} | " + " | ".join(cells) + " |")
    return L


def controls(qs: list[dict], commit: str, corpora: dict) -> str:
    corp = corpora[(commit, False)]
    rng = random.Random(0)
    present = {corpus.section_of(i) for i in corp.ids}
    o, r = [], []
    for q in qs:
        gold = [g for g in q["gold"] if g in present]
        if gold:
            o.append(score(gold + rng.sample(corp.ids, K), gold))
            r.append(score(rng.sample(corp.ids, 20), gold))
    om = {k: mean(x[k] for x in o) for k in METRICS}
    rm = {k: mean(x[k] for x in r) for k in METRICS}
    ok = all(v == 1 for v in om.values()) and all(v < 0.1 for v in rm.values())
    return (f"Controls: oracle {' / '.join(f'{om[k]:.3f}' for k in METRICS)}, random "
            f"{' / '.join(f'{rm[k]:.3f}' for k in METRICS)} (recall@5 / MRR / nDCG@5) — "
            + ("the metrics move both ways." if ok else "**a control failed: nothing below is trusted.**"))


SINGLES = [
    BASELINE,
    Config("pool 50", pool=50),
    Config("pool 100", pool=100),
    Config("BM25 alone, pool 20", first="bm25"),
    Config("hybrid (BM25 + dense, RRF), pool 20", first="hybrid"),
    Config("hybrid, pool 50", first="hybrid", pool=50),
    Config("heading path, bi-encoder", embed_header=True),
    Config("heading path, reranker", rerank_text="header"),
    Config("heading path, both", embed_header=True, rerank_text="header"),
    Config("5 distinct sections", by_section=True),
    Config("structural chunks", structural=True),
    Config("bge reranker, with path", reranker=RERANK_BGE),
]


BGE = dict(reranker=RERANK_BGE)
STACKED = [
    BASELINE,
    Config("bge", **BGE),
    Config("bge, hybrid pool 20", first="hybrid", **BGE),
    Config("bge, hybrid pool 50", first="hybrid", pool=50, **BGE),
    Config("bge, heading path", rerank_text="header", **BGE),
    Config("bge, 5 distinct sections", by_section=True, **BGE),
    Config("bge, hybrid 50, 5 sections", first="hybrid", pool=50, by_section=True, **BGE),
    Config("bge, hybrid 50, heading path, 5 sections", first="hybrid", pool=50, rerank_text="header", by_section=True, **BGE),
    Config("MiniLM, heading path, 5 sections", rerank_text="header", by_section=True),
]


# Chosen on dev, 2026-11-27, before the held-out half or the gate was run:
# the best stack, the cheapest bge change that cleared zero on two metrics,
# and the best that keeps today's reranker.
FINAL = [
    BASELINE,
    Config("A: MiniLM, heading path, 5 sections", rerank_text="header", by_section=True),
    Config("B: bge, heading path", rerank_text="header", **BGE),
    Config("C: bge, hybrid 50, heading path, 5 sections", first="hybrid", pool=50, rerank_text="header",
           by_section=True, **BGE),
]


def measure(configs: list[Config], qs: list[dict], commit: str, cache: Cache, corpora: dict) -> dict[str, dict]:
    out = {}
    for cfg in configs:
        out[cfg.name] = run(cfg, qs, commit, cache, corpora)
        cache.save()
    return out


# Uncached reranking, per question, measured 2026-11-27 on an Apple-silicon
# Mac (16 GB) with the candidates' text given; CI's runner is a CPU like the
# second pair, or slower. The first stage is under 5 ms either way.
LATENCY = {("MiniLM", 20): (68, 178), ("MiniLM", 50): (140, 346), ("bge", 20): (1210, 2612), ("bge", 50): (2572, 5444)}


def class_rows(cfgs: list[Config], qs: list[dict], pin: str, cache: Cache, corpora: dict) -> list[str]:
    cls = [q for q in qs if PLATFORM_Q.search(q["question"])]
    res = {c.name: run(c, cls, pin, cache, corpora) for c in cfgs}
    L = ["| Question | Gold | " + " | ".join(c.name.split(":")[0] for c in cfgs) + " | C's top 3 sections |",
         "|---|---|" + "---|" * (len(cfgs) + 1)]
    for q in cls:
        cells = [f"{res[c.name][q['id']]['recall@5']:.1f}" for c in cfgs]
        L.append(f"| {q['id']} {q['question']} | {', '.join(q['gold'])} | " + " | ".join(cells) +
                 f" | {', '.join(res[cfgs[-1].name][q['id']]['top'])} |")
    L.append("| mean | | " + " | ".join(f"{mean(r['recall@5'] for r in res[c.name].values()):.3f}" for c in cfgs) + " | |")
    return L


def robustness(cfgs: list[Config], qs: list[dict], a: str, b: str, cache: Cache, corpora: dict) -> list[str]:
    L = ["| Configuration | Questions | recall@5 | MRR | Questions whose recall@5 moved | Chunk texts changed |",
         "|---|---|---|---|---|---|"]
    for cfg in cfgs:
        ra, rb = run(cfg, qs, a, cache, corpora), run(cfg, qs, b, cache, corpora)
        ids = sorted(set(ra) & set(rb))
        moved = [f"{i} {ra[i]['recall@5']:.1f}→{rb[i]['recall@5']:.1f}" for i in ids if ra[i]["recall@5"] != rb[i]["recall@5"]]
        ta = {c.text for c in corpora[(a, cfg.structural)].chunks}
        tb = {c.text for c in corpora[(b, cfg.structural)].chunks}
        L.append(f"| {cfg.name} | {len(ids)} | {mean(ra[i]['recall@5'] for i in ids):.3f} → {mean(rb[i]['recall@5'] for i in ids):.3f} | "
                 f"{mean(ra[i]['mrr'] for i in ids):.3f} → {mean(rb[i]['mrr'] for i in ids):.3f} | {', '.join(moved) or 'none'} | "
                 f"{len(tb - ta)} of {len(tb)} |")
    return L


def report() -> str:
    cache, corpora = Cache(), {}
    v2 = load(V2)
    dev, held = split_v2(v2)
    gate_pin = corpus.PIN.read_text().strip()[:7]
    gate_qs = [q for q in load(corpus.ROOT / "data" / "golden.jsonl") if q["gold"]]

    def block(title: str, configs: list[Config], qs: list[dict], pin: str) -> list[str]:
        res = measure(configs, qs, pin, cache, corpora)
        ids = sorted(set.intersection(*(set(r) for r in res.values())))
        return [f"### {title}\n", controls(qs, pin, corpora) + "\n", *table(res, BASELINE.name, ids), ""]

    n_dev, n_held = sum(bool(q["gold"]) for q in dev), sum(bool(q["gold"]) for q in held)
    L = ["# Retrieval experiments\n",
         "Generated by `uv run python -m mobium_rag.experiments` from cached embeddings and reranker scores "
         "(data/index/experiments/; a cold run takes about an hour, most of it the bge reranker). Every change is "
         "measured against the two-stage retriever the gate runs — bi-encoder top 20, MiniLM reranker reading the "
         "file name — question by question, with a paired bootstrap (4,000 resamples, 95% interval). **✓** marks an "
         "interval above zero, **✗** one below; a change counts only with a ✓.\n",
         f"**Questions.** Chosen on `dev`, confirmed on `held-out`: golden set v2 (`data/golden-v2-proposed.jsonl`, "
         f"{len(v2)} questions at `{V2_PIN}`, **not yet reviewed by a person**) split in two by area and kind "
         f"(`split_v2`, seed 0): {n_dev} and {n_held} questions with gold. The gate's {len(gate_qs)} reviewed questions "
         f"at `{gate_pin}` are run last, as a confirmation; nothing was chosen on them.\n",
         "**Columns.** recall@5, MRR and nDCG@5 over the 5 sections returned (MRR is over those 5). first@N: the share "
         "of gold sections among the first stage's N candidates, before any reranking. ceiling@5: recall@5 if the "
         "reranker put every gold candidate of its pool first — the most any reranker of that pool could reach. "
         "Time is under [Cost](#cost).\n",
         "## What was found\n",
         "- **Nothing held on held-out questions.** Of the four configurations fixed on dev, none excluded zero on "
         "held-out or on the gate. The fullest, C (bge on a hybrid pool of 50, heading path, 5 sections), was the only "
         "one ahead on every metric of both, by 0.012 to 0.056; B, bge alone with the heading path, fell behind on the "
         "gate. The floors stay where they are (evaluate.py).",
         "- **The first stage is not where most of the loss is.** Dense first@50 is 0.87 to 0.97 across the sets; hybrid "
         "BM25 + dense raises the pool's ceiling (to 0.956 on dev, 0.967 on held-out, 0.969 on the gate) and the "
         "reranker turns little of it into recall@5. A wider pool alone lowers MRR: MiniLM ranks more distractors "
         "above the gold.",
         "- **The \"runs on X\" class is mostly a labeling question, not a ranking one.** See [below](#the-runs-on-x-class).",
         "- **Structural chunking is robust and less accurate.** The one-bullet edit of mobiumdev/mobium#194 changed 9 "
         "chunks under today's chunking and moved a question; cut at list items it changed 2 and moved none. It lost "
         "recall@5 on held-out (0.722 against 0.789), so it is not adopted.",
         "- **5 distinct sections never hurts.** Returning the reranker's best part of each section, rather than 5 "
         "parts that may repeat one, keeps every section the baseline returns, in its order, and fills the slots "
         "repeats took: no metric can fall. Alone on dev it raised recall@5 by 0.022, at the edge of zero.",
         "",
         "## Dev: one change at a time\n"]
    L += block(f"Dev, {V2_PIN}", SINGLES, dev, V2_PIN)
    L += ["## Dev: stacked\n",
          "The bge reranker gained most alone and the hybrid pool left the most ceiling, so the next round put a stronger "
          "reranker on the wider pool and added the changes that did not hurt.\n"]
    L += block(f"Dev, {V2_PIN}", STACKED, dev, V2_PIN)
    L += ["## Confirmation\n",
          "Four configurations, fixed from the dev results before either set below was run (`FINAL`).\n"]
    L += block(f"Held-out, {V2_PIN}", FINAL, held, V2_PIN)
    L += block(f"Gate, {gate_pin} (reported last)", FINAL, gate_qs, gate_pin)
    L += ["## The runs-on-X class\n",
          "Questions whose wording asks whether Mobium runs on, supports or drives something (`PLATFORM_Q`, fixed before "
          "any result). Recall@5 per question:\n"]
    L += class_rows(FINAL, gate_qs, gate_pin, cache, corpora)
    L += ["",
          "Why they miss, read from the passages:\n",
          "- **HarmonyOS, KaiOS, BlackBerry (q055, q059, q060)**: the gold section, README \"Drivers for other platforms\", "
          "names none of them; it says a platform nobody has written is a driver. The passage every configuration ranks "
          "first, ROADMAP \"Next\", says \"HarmonyOS, KaiOS and BlackBerry: no plans to implement at the moment; anyone "
          "can write a driver\" — the answer, in a section the labels leave out. Whether it is gold is for the person "
          "reviewing the set; no retriever change should be judged by it until then.",
          "- **Tizen, Sauce Labs (q058, q061)**: neither word is anywhere in the corpus, so keyword search cannot help, and "
          "the answer is a general rule. MiniLM finds the README section for Tizen; bge, reading for the platform's "
          "name, ranks a TV-related section above it, and neither finds the ROADMAP entry for Sauce Labs. A rewrite of the question into \"supported platforms / drivers\" would fix these by fitting them: it "
          "needs a model call, or a rule written for this class, and was not run.",
          "- The gold section is among the first 100 candidates for 9 of the 10: the loss is the reranker's, and for "
          "q055, q059 and q060 it is right to prefer the passage that names the platform.",
          "",
          "v2 has 2 questions of this class (g007, g017); it should have more before a fix for the class can be "
          "chosen without the gate.\n",
          "## Robustness\n",
          "Each configuration again at the nearest commit that changed the docs. Only questions whose gold sections exist at "
          "both commits are counted.\n"]
    struct = Config("structural chunks", structural=True)
    for title, qs, a, b in ((f"Gate, {gate_pin} → {NEIGHBOR[gate_pin]}", gate_qs, gate_pin, NEIGHBOR[gate_pin]),
                            (f"Held-out, {V2_PIN} → {NEIGHBOR[V2_PIN]}", held, V2_PIN, NEIGHBOR[V2_PIN]),
                            ("The ROADMAP edit of mobiumdev/mobium#194, 5b27730 → 663b4c8, gate questions", gate_qs, "5b27730", "663b4c8")):
        L += [f"### {title}\n", *robustness([BASELINE, struct, FINAL[1], FINAL[-1]], qs, a, b, cache, corpora), ""]
    L += ["## Cost\n",
          "Reranking one question, uncached (ms; `LATENCY`). The bge reranker is a 2.2 GB download; on CI's CPU it is the "
          "reason the gate leaves it out.\n",
          "| Reranker | Pool | Apple silicon (MPS) | CPU |", "|---|---|---|---|"]
    L += [f"| {m} | {n} | {a} | {c} |" for (m, n), (a, c) in LATENCY.items()]
    L += ["",
          "## Not run\n",
          "- **Query rewriting, multi-query and HyDE**: each needs a model call per question, which makes retrieval "
          "non-deterministic unless cached, and the class it is most likely to help is the one with no held-out questions.",
          "- **Synthetic section summaries (document expansion)**: one model call per section, 875 at this pin; the same "
          "objection, and the heading path, which is free, did not hold.",
          "- **Label changes**: the misses above that are answered by an unlabeled section go to the v2 review, where a "
          "person decides. No label was changed to raise a score.",
          ""]
    cache.save()
    OUT.write_text("\n".join(L))
    return OUT.read_text()


if __name__ == "__main__":
    print(report())
