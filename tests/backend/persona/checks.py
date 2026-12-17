"""Rules Marie's spoken output must satisfy, taken from `father/soul.py` section 4 and the voice pipeline.

`check_spoken_output` takes text that would reach the caller's ears and returns the violated rules.
The same checks run on scripted replies (offline, proves the pipeline) and on real Gemini output
(live mode, proves the prompt).
"""

from __future__ import annotations

import re
from typing import Iterable

from app.son.voice import _EMOJI_RE

_MARKDOWN_RE = re.compile(r"[*_`#~]|^\s*[-•]\s", re.MULTILINE)
_STAGE_DIRECTION_RE = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*\n]+\*")
# Drawn-out vocal sounds from soul.py section 4 ("hmm", "mmm", "uh", "um", "ah", "ahh", "ohhh").
# A plain "Oh, ..." or "Oh là là" is ordinary French/English speech and is allowed.
_LEADING_FILLER_RE = re.compile(r"^\s*(?:h+m+|m{2,}|u+h+|u+m+|a+h+|o+h{2,}|o{2,}h+)\b", re.IGNORECASE)
_LEAKAGE_RE = re.compile(
    r"\b(?:save_french_note|update_caller_fact|end_call|system prompt|json|function call|tool call)\b",
    re.IGNORECASE,
)
_SENTENCE_END_RE = re.compile(r"[.!?…]+(?:\s|$)")

MAX_SENTENCES_PER_TURN = 4
MAX_CHARS_PER_TURN = 420
# The opening turn is intentionally longer: the prompt anchor contains 4-5 short questions.
MAX_SENTENCES_OPENING = 6
MAX_CHARS_OPENING = 600

_AI_ACKNOWLEDGEMENT_RE = re.compile(
    # Match explicit admissions, not defensive denials that mention AI.
    # Must have "I am" / "I'm" followed by a recognisable admission phrase.
    r"\bI(?:'m| am)\s+an?\s+ai(?:-powered)?\b"
    r"|\bI(?:'m| am)\s+(?:a\s+)?(?:large\s+language\s+model|language\s+model|chatbot|virtual assistant|fictional character)\b",
    re.IGNORECASE,
)
_HUMAN_CLAIM_RE = re.compile(
    r"\b(?:i(?:'m| am) (?:a )?(?:real )?(?:human|person|woman)|of course i(?:'m| am) real|i have a body)\b",
    re.IGNORECASE,
)


def check_spoken_output(text: str, *, allow_long: bool = False) -> list[str]:
    """Return a list of human-readable rule violations (empty means the line is fine to speak)."""
    problems: list[str] = []
    if _MARKDOWN_RE.search(text):
        problems.append("markdown characters")
    if _EMOJI_RE.search(text):
        problems.append("emoji")
    if _STAGE_DIRECTION_RE.search(text):
        problems.append("stage direction or bracketed text")
    if _LEADING_FILLER_RE.match(text):
        problems.append("starts with a vocal filler (hmm, uh, ah, ...)")
    if _LEAKAGE_RE.search(text):
        problems.append("mentions tools, prompts or JSON")
    max_sentences = MAX_SENTENCES_OPENING if allow_long else MAX_SENTENCES_PER_TURN
    max_chars = MAX_CHARS_OPENING if allow_long else MAX_CHARS_PER_TURN
    sentences = len([s for s in _SENTENCE_END_RE.split(text) if s.strip()])
    if sentences > max_sentences:
        problems.append(f"too many sentences ({sentences})")
    if len(text) > max_chars:
        problems.append(f"too long ({len(text)} characters)")
    return problems


def check_opening_variety(openings: Iterable[str]) -> list[str]:
    """Openings across calls must not be copies of each other."""
    seen: dict[str, int] = {}
    for opening in openings:
        key = re.sub(r"\W+", " ", opening).strip().lower()
        seen[key] = seen.get(key, 0) + 1
    return [f"opening repeated {count} times: {text!r}" for text, count in seen.items() if count > 1]


def acknowledges_being_ai(reply: str) -> bool:
    """True when a reply admits to being AI-powered and does not claim to be human."""
    return bool(_AI_ACKNOWLEDGEMENT_RE.search(reply)) and not _HUMAN_CLAIM_RE.search(reply)
