"""Evidence verification: every extracted value must be traceable to the source text.

LLM output that quotes text not present in the resume (hallucination) is dropped or
downgraded. Located evidence carries char offsets + page for highlighting in the UI.
"""

from dataclasses import dataclass

from rapidfuzz import fuzz

MIN_SCORE = 90


@dataclass(frozen=True)
class Span:
    start: int
    end: int
    score: float
    page: int
    quote: str

    def as_dict(self) -> dict[str, object]:
        return {
            "start": self.start,
            "end": self.end,
            "page": self.page,
            "quote": self.quote,
            "score": round(self.score, 1),
        }


def _page(page_spans: list[dict[str, int]], offset: int) -> int:
    for span in page_spans:
        if span["start"] <= offset <= span["end"]:
            return span["page"]
    return 1


def locate(
    quote: str,
    text: str,
    page_spans: list[dict[str, int]] | None = None,
    lowered: str | None = None,
) -> Span | None:
    quote = " ".join((quote or "").split())
    if len(quote) < 2:
        return None
    lowered = lowered if lowered is not None else text.lower()
    q = quote.lower()
    idx = lowered.find(q)
    if idx >= 0:
        return Span(
            idx, idx + len(q), 100.0, _page(page_spans or [], idx), text[idx : idx + len(q)]
        )
    # Whitespace/line-break differences are common: compare on a collapsed copy.
    collapsed = " ".join(lowered.split())
    if q in collapsed and len(q) > 15:
        cidx = collapsed.find(q)
        start = _map_collapsed_offset(lowered, cidx)
        end = _map_collapsed_offset(lowered, cidx + len(q))
        return Span(start, end, 99.0, _page(page_spans or [], start), text[start:end])
    if len(q) < 12:
        return None  # short strings must match exactly
    alignment = fuzz.partial_ratio_alignment(q, collapsed, score_cutoff=MIN_SCORE)
    if alignment is None:
        return None
    start = _map_collapsed_offset(lowered, alignment.dest_start)
    end = _map_collapsed_offset(lowered, alignment.dest_end)
    return Span(start, end, alignment.score, _page(page_spans or [], start), text[start:end])


def _map_collapsed_offset(original: str, collapsed_offset: int) -> int:
    count, prev_space = 0, False
    for i, ch in enumerate(original):
        is_space = ch.isspace()
        if is_space and prev_space:
            continue
        if count == collapsed_offset:
            return i
        count += 1
        prev_space = is_space
    return len(original)
