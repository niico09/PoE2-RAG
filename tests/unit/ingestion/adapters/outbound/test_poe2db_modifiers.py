"""Shared poe2db modifier tuple construction."""

from poe2_rag.ingestion.adapters.outbound.poe2db.modifiers import parse_modifiers
from poe2_rag.shared.domain import ModifierKind


def test_parse_modifiers_keeps_clean_values_and_skips_text_only_lines() -> None:
    modifiers = parse_modifiers(
        [
            "+20 to maximum Life",
            "Adds 5 to 10 Physical Damage",
            "10% increased Elemental Resistances",
        ]
    )

    assert [
        (modifier.stat, modifier.value, modifier.kind) for modifier in modifiers
    ] == [
        ("maximum Life", 20.0, ModifierKind.FLAT),
        ("Elemental Resistances", 10.0, ModifierKind.INCREASED),
    ]
