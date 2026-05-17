from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional


Condition = Callable[[dict], bool]


def _num(val, default: int = 0) -> int:
    if val is None:
        return default
    m = re.match(r"\d+", str(val).strip())
    return int(m.group()) if m else default


@dataclass(frozen=True)
class Question:
    key: str
    prompt: str
    kind: str          # "scale" | "text" | "yes_no" | "photo"
    ack: str = "✓"
    condition: Optional[Condition] = None


# ── Exact question list from openclaw history ─────────────────────────────────
QUESTIONS: list[Question] = [
    Question(
        key="stimmung",
        prompt="Wie ist deine Stimmung heute? (1–10)",
        kind="scale",
        ack="✓",
    ),
    Question(
        key="stress_wert",
        prompt="Wie hoch ist dein Stress heute? (1–10)",
        kind="scale",
        ack="✓",
    ),
    Question(
        key="stress_text",
        prompt="Was stresst dich gerade?",
        kind="text",
        ack="✓",
        condition=lambda e: _num(e.get("stress_wert")) >= 2,
    ),
    Question(
        key="angst_wert",
        prompt="Wie hoch ist deine Angst heute? (1–10)",
        kind="scale",
        ack="✓",
    ),
    Question(
        key="angst_text",
        prompt="Welche Ängste sind das?",
        kind="text",
        ack="✓",
        condition=lambda e: _num(e.get("angst_wert")) >= 2,
    ),
    Question(
        key="schlaf",
        prompt="Wie geschlafen? (1–10)",
        kind="scale",
        ack="✓",
    ),
    Question(
        key="abendessen",
        prompt="Was hast du gestern gegessen?",
        kind="text",
        ack="✓",
    ),
    Question(
        key="alkohol",
        prompt="Hast du gestern Alkohol getrunken? (Ja/Nein)",
        kind="yes_no",
        ack="✓",
    ),
    Question(
        key="alkohol_text",
        prompt="Was und wie viel Alkohol?",
        kind="text",
        ack="✓",
        condition=lambda e: (e.get("alkohol") or "").strip().lower() == "ja",
    ),
    Question(
        key="sport",
        prompt="Hast du gestern Sport gemacht? (Ja/Nein/Was)",
        kind="text",
        ack="✓",
    ),
    Question(
        key="zyklustag",
        prompt="An welchem Zyklustag befindest du dich?",
        kind="text",
        ack="✓",
    ),
    Question(
        key="haut_text",
        prompt="Wie sieht deine Haut heute aus?",
        kind="text",
        ack="✓",
    ),
    Question(
        key="pflegeprodukte",
        prompt="Welche Pflegeprodukte hast du gestern verwendet?",
        kind="text",
        ack="✓",
    ),
    Question(
        key="foto_pfad",
        prompt="Bitte schick mir ein Foto deines Gesichts 📸",
        kind="photo",
        ack="✓ Foto gespeichert.",
    ),
]


def applicable_questions(entry: dict) -> list[tuple[int, Question]]:
    """Return (index, question) pairs that apply given current entry values."""
    return [
        (i, q) for i, q in enumerate(QUESTIONS)
        if q.condition is None or q.condition(entry)
    ]


def next_applicable_index(entry: dict, after_global_idx: int) -> Optional[int]:
    """Return the next global index of a question that applies, after after_global_idx."""
    for i in range(after_global_idx + 1, len(QUESTIONS)):
        q = QUESTIONS[i]
        if q.condition is None or q.condition(entry):
            return i
    return None
