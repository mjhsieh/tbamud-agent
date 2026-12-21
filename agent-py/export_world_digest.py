#!/usr/bin/env python3
"""Export a human-readable Markdown world digest from MemoryStore JSON.

Usage:
    python3 agent-py/export_world_digest.py
    python3 agent-py/export_world_digest.py --memory agent-py/memory_agy.json --out -
"""

from __future__ import annotations

import argparse
import collections
import pathlib
import sys

HERE = pathlib.Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from mud_lib.memory import MemoryStore  # noqa: E402


def render_world_digest(store: MemoryStore) -> str:
    rooms = store.data.get("rooms", {})
    cards = store.data.get("zone_cards", {})
    grouped: dict[str, list[str]] = collections.defaultdict(list)
    card_by_name = {c.get("name", zid): (zid, c) for zid, c in cards.items()}

    for room_key in sorted(rooms):
        card = store.find_zone_card(room_key)
        zname = card.get("name", "Unclassified") if card else "Unclassified"
        grouped[zname].append(room_key)

    lines = [
        "# World Digest",
        "",
        f"Mapped rooms: **{len(rooms)}** | Zone cards: **{len(cards)}** | Considered mobs: **{len(store.data.get('mob_consider', {}))}**",
        "",
        "## Latest Score",
        "```text",
        str(store.data.get("latest_score", "")).strip(),
        "```",
        "",
        "## Zones (Tier 0)",
    ]

    for zname in sorted(grouped, key=lambda n: (n == "Unclassified", -len(grouped[n]), n)):
        zrooms = grouped[zname]
        lines.append("")
        lines.append(f"### {zname} ({len(zrooms)} rooms)")
        if zname in card_by_name:
            _, card = card_by_name[zname]
            lines.append(f"- **Levels:** {card.get('levels', '?')}")
            if card.get("entry"):
                lines.append(f"- **Entry:** `{card['entry']}`")
            if card.get("services"):
                lines.append("- **Services:** " + ", ".join(card["services"]))
            if card.get("hazards"):
                lines.append("- **Hazards:** " + "; ".join(card["hazards"]))
        sample_titles = list(dict.fromkeys(r.split(" | ", 1)[0].split(" [", 1)[0] for r in zrooms))[:10]
        if sample_titles:
            lines.append("- **Sample rooms:** " + ", ".join(sample_titles))

    yields = store.data.get("mob_yield", {})
    if yields:
        top = sorted(
            (
                (m, v["total_xp"] // max(1, v["kills"]), v["total_gold"] // max(1, v["kills"]), v["kills"])
                for m, v in yields.items()
                if v.get("kills", 0) > 0
            ),
            key=lambda item: item[1],
            reverse=True,
        )[:10]
        if top:
            lines.extend(["", "## Top Yield Mobs", "| Mob | Avg XP | Avg Gold | Kills |", "| --- | ---: | ---: | ---: |"])
            for mob, avg_xp, avg_g, kills in top:
                lines.append(f"| {mob} | {avg_xp} | {avg_g} | {kills} |")

    snippets = store.data.get("snippets", {})
    if snippets:
        lines.extend(["", "## Tier 2 Snippets (Signs / NPC Facts)"])
        for key, items in sorted(snippets.items()):
            title = key.split(" | ", 1)[0]
            for item in items:
                lines.append(f"- **{title}:** {item}")

    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser(description="Export a Markdown world digest from MemoryStore JSON")
    parser.add_argument("--memory", type=pathlib.Path, default=HERE / "memory_agy.json")
    parser.add_argument("--out", default=str(HERE.parent / "docs" / "world-digest.md"), help="Output path, or '-' for stdout")
    args = parser.parse_args()

    store = MemoryStore(args.memory)
    md = render_world_digest(store)
    if args.out == "-":
        print(md, end="")
    else:
        out_path = pathlib.Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(md, encoding="utf-8")
        print(f"Wrote {out_path} ({len(md)} bytes)")


if __name__ == "__main__":
    main()
