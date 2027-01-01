"""Word search over document text: BM25 ranking with a phrase boost, and the evidence check that allows a refusal.

Adapted from askdocs (same author, MIT), without the optional meaning search."""

import math
import re
from collections import Counter
from dataclasses import dataclass

K1 = 1.2
B = 0.75
PHRASE_BOOST = 0.5
# Share of the question's term weight that the best passage must contain.
MIN_COVERAGE = 0.5
STOP_WORDS = frozenset(
    "a about after all also am an and any are as at be been before being but by can could did do "
    "does doing for from get gets had has have having he her his how i if in into is it its long "
    "many may me might much must my need needed needs no not of on one or our should so some such than "
    "that the their them then there these they this those to under until up was we were what when "
    "where which who whom why will with within would you your".split()
)


def stem(word: str) -> str:
    """Deliberately small suffix stripping; it only has to treat both sides the same way."""
    if len(word) <= 3 or not word.isalpha():
        return word
    if word.endswith("ies"):
        word = word[:-3] + "y"
    elif word.endswith("sses"):
        word = word[:-2]
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for suffix in ("ing", "ed"):
        if word.endswith(suffix) and len(word) - len(suffix) >= 3:
            word = word[: -len(suffix)]
            if word[-1] == word[-2] and word[-1] not in "lsz":
                word = word[:-1]
            break
    if len(word) > 3 and word.endswith("e"):
        word = word[:-1]
    return word


def tokens(text: str) -> list[str]:
    words = re.findall(r"[^\W_]+", text.lower().replace("’", "'").replace("'s", ""))
    return [stem(w) for w in words if w not in STOP_WORDS]


@dataclass
class Passage:
    doc_id: int
    name: str
    page: int
    sentences: list[str]


@dataclass
class Hit:
    passage: Passage
    score: float
    coverage: float
    highlight: set[int]  # indexes into passage.sentences
    index: int = 0  # position of the passage in the list that was searched


def search(passages: list[Passage], question: str, limit: int = 3) -> list[Hit]:
    """Best passages, one per page. An empty list means "not found in these documents"."""
    query = list(dict.fromkeys(tokens(question)))
    if not passages or not query:
        return []
    # shortcut: tokenises every passage per question; store an inverted index if libraries get big
    docs = [tokens(" ".join(p.sentences)) for p in passages]
    counts = [Counter(d) for d in docs]
    n = len(docs)
    average = sum(map(len, docs)) / n or 1.0
    df = {t: sum(t in c for c in counts) for t in query}
    idf = {t: math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5)) for t in query}
    total = sum(idf.values()) or 1.0
    ordered = tokens(question)
    pairs = {(a, b) for a, b in zip(ordered, ordered[1:]) if a != b}

    hits: list[Hit] = []
    for index, (passage, words, count) in enumerate(zip(passages, docs, counts)):
        score = sum(
            idf[t] * count[t] * (K1 + 1) / (count[t] + K1 * (1 - B + B * len(words) / average))
            for t in query
            if t in count
        )
        if not score:
            continue
        adjacent = set(zip(words, words[1:]))
        score += PHRASE_BOOST * sum(idf[a] + idf[b] for a, b in pairs & adjacent)
        coverage = sum(idf[t] for t in query if t in count) / total
        hits.append(Hit(passage, score, coverage, set(), index))

    hits.sort(key=lambda h: h.score, reverse=True)
    hits = [h for h in hits if h.coverage >= MIN_COVERAGE]
    best: dict[tuple[int, int], Hit] = {}
    for hit in hits:
        best.setdefault((hit.passage.doc_id, hit.passage.page), hit)
    top = list(best.values())[:limit]
    for hit in top:
        hit.highlight = _highlight(hit.passage.sentences, idf)
    return top


def _highlight(sents: list[str], idf: dict[str, float]) -> set[int]:
    """The strongest sentence, plus a second one only if it adds question terms.
    A passage found by meaning alone shares no question words, so all of it is shown."""
    found = [set(tokens(s)) & idf.keys() for s in sents]
    if not any(found):
        return set(range(len(sents)))
    first = max(range(len(sents)), key=lambda i: sum(idf[t] for t in found[i]))
    chosen = {first}

    def gain(i: int) -> float:
        return sum(idf[t] for t in found[i] - found[first])

    second = max(range(len(sents)), key=gain)
    if gain(second) > 0:
        chosen.add(second)
    return chosen


_ABBREVIATION = re.compile(r"(?:\b(?:Mr|Mrs|Ms|Dr|Prof|St|No|Fig|Sec|vs|etc|approx|e\.g|i\.e)|\b[A-Z])\.$")


def _blocks(text: str) -> list[str]:
    """Join wrapped lines; break at blank lines, bullets and short heading-like lines."""
    lines = [line.strip() for line in text.splitlines()]
    width = max(map(len, lines), default=0)
    blocks = [""]
    for i, line in enumerate(lines):
        following = lines[i + 1] if i + 1 < len(lines) else ""
        if not line:
            blocks.append("")
            continue
        if re.match(r"(?:[-*•#]|\d+[.)])\s", line):
            blocks.append("")
        blocks[-1] += line[:-1] if re.search(r"[a-z]-$", line) else line + " "
        if line.startswith("#") or (len(line) < width * 0.6 and following[:1].isupper()):
            blocks.append("")
    return [" ".join(b.split()) for b in blocks if b.strip()]


def sentences(text: str, max_words: int = 60) -> list[str]:
    out: list[str] = []
    for block in _blocks(text):
        parts: list[str] = []
        for piece in re.split(r"(?<=[.!?])\s+(?=[\"'(\[]?[A-Z0-9])", block):
            if parts and _ABBREVIATION.search(parts[-1]):
                parts[-1] += " " + piece
            else:
                parts.append(piece)
        for part in parts:
            words = part.split()  # tables and lists can have no punctuation at all
            out += [" ".join(words[i : i + max_words]) for i in range(0, len(words), max_words)]
    return out


def chunk_pages(pages: list[str], size: int = 3, max_words: int = 90) -> list[tuple[int, list[str]]]:
    """(page number, sentences). A chunk never crosses a page; neighbours share one sentence."""
    chunks: list[tuple[int, list[str]]] = []
    for number, text in enumerate(pages, 1):
        sents = sentences(text)
        start = 0
        while start < len(sents):
            end = start + 1
            words = len(sents[start].split())
            while end < len(sents) and end - start < size and words + len(sents[end].split()) <= max_words:
                words += len(sents[end].split())
                end += 1
            chunks.append((number, sents[start:end]))
            if end >= len(sents):
                break
            start = end - 1 if end - start > 1 else end
    return chunks
