"""The conservative modifier-mapping rule shared by poe2db gem and item pages."""

from __future__ import annotations

import re
from collections.abc import Sequence

from poe2_rag.shared.domain import Modifier, ModifierKind

PERCENT_MODIFIER = re.compile(
    r"^(?:.*?)(\d+(?:\.\d+)?)% (increased|reduced|more|less) (.+)$"
)
FLAT_MODIFIER = re.compile(r"^\+(\d+(?:\.\d+)?) (?:to )?(.+)$")

_PERCENT_KINDS = {
    "increased": ModifierKind.INCREASED,
    "reduced": ModifierKind.REDUCED,
    "more": ModifierKind.MORE,
    "less": ModifierKind.LESS,
}


def parse_modifier(line: str) -> Modifier | None:
    """Map one clean modifier; ranges and other wording remain text without a structured value."""
    percent = PERCENT_MODIFIER.fullmatch(line)
    if percent is not None:
        return Modifier(
            _stat(percent.group(3)),
            float(percent.group(1)),
            _PERCENT_KINDS[percent.group(2)],
        )
    flat = FLAT_MODIFIER.fullmatch(line)
    if flat is not None:
        return Modifier(_stat(flat.group(2)), float(flat.group(1)), ModifierKind.FLAT)
    return None


def parse_modifiers(lines: Sequence[str]) -> tuple[Modifier, ...]:
    """Map every clean modifier and leave ranges and other wording as text only."""
    return tuple(
        modifier
        for line in lines
        if (modifier := parse_modifier(line)) is not None
    )


def _stat(text: str) -> str:
    return text.strip().rstrip(".")
