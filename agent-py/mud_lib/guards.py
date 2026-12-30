"""NPC protection, command translation, and pre/post-LLM guardrails."""

from __future__ import annotations

import re
from typing import Any

from mud_lib.parser import DIR_ALIASES, REVERSE_DIR, is_in_combat
from mud_lib.skills import PROTECTED_ITEMS, is_protected_item, load_world_config

DEFAULT_PERSONALITY = "Follow HINT; otherwise explore safe rooms, consider/fight safe mobs for XP, and collect coins."
LEGACY_DEFAULT_PERSONALITIES = frozenset({
    "Prioritize: 1) thirst (drink fountain) > 2) hunger (eat/buy food) > 3) gold coins (fight safe mobs & 'get all corpse').",
})
_NEEDS_NONE_OVERRIDE = "Needs=none (do NOT drink/eat/recover). Focus on GOAL."
_GUARD_KEYWORDS = ("cityguard", "peacekeeper")
_SEVERE_DMG_MARKERS = (
    "massacres you",
    "obliterates you",
    "annihilates you",
    "that really did hurt",
    "stop bleeding",
)
_PROTECTED_NPCS = (
    "weaponsmith", "armorer", "baker", "shopkeeper", "waiter",
    "maid", "guildmaster", "receptionist", "bartender", "soul",
)
# NPCs that are friendly only inside a specific zone (e.g. mercenaries in
# Midgaard's thieves' alley) but may be valid kill targets elsewhere.
_WORLD_CFG = load_world_config()
_ZONE_PROTECTED_NPCS = {
    str(k).lower(): tuple(str(v).lower() for v in vals)
    for k, vals in _WORLD_CFG.get("zone_protected_npcs", {"midgaard": ["mercenary"]}).items()
}
_HUNT_TARGETS = tuple(_WORLD_CFG.get("hunt_targets", ("The Edge Of The Forest", "The Plains", "The Grand Sewer")))


def _current_zone_name(session) -> str:
    memory = getattr(session, "memory", None)
    room = getattr(session, "current_room", None)
    if not memory or not room or not hasattr(memory, "find_zone_card"):
        return ""
    card = memory.find_zone_card(room)
    if not card:
        return ""
    return str(card.get("name", "")).strip().lower()


def is_zone_scoped_protected(name: str) -> bool:
    """Return True for NPC keywords protected only in certain zones."""
    low = name.strip().lower()
    return any(
        any(tok in low for tok in tokens)
        for tokens in _ZONE_PROTECTED_NPCS.values()
    )


def is_protected_npc(name: str, session=None) -> bool:
    """Return True if a target is protected/friendly in the current context."""
    low = name.strip().lower()
    if any(tok in low for tok in _PROTECTED_NPCS):
        return True
    if not is_zone_scoped_protected(low):
        return False
    if session is None:
        return True
    zone = _current_zone_name(session)
    if not zone:
        return False
    return any(tok in low for tok in _ZONE_PROTECTED_NPCS.get(zone, ()))


def effective_mob_role(session, target: str) -> str | None:
    """Return stored role, ignoring zone-scoped friendly roles outside their zone."""
    role = session.memory.get_mob_role(target) if getattr(session, "memory", None) else None
    if (
        role in ("peaceful", "vendor", "guard")
        and is_zone_scoped_protected(target)
        and not is_protected_npc(target, session)
    ):
        return None
    return role


def can_afford_purchase(gold: int, price: int, reserve: int = 30) -> tuple[bool, str]:
    """Enforce food gold reserve and >50% spend confirmation rule for vendor buys."""
    if price < 0:
        return False, "invalid price"
    if gold - price < reserve:
        return False, f"keeps < {reserve}g reserve ({gold}g - {price}g)"
    if price > gold * 0.5:
        return False, f"confirm >50% gold spend ({price}g / {gold}g)"
    return True, "ok"


def extract_hint_command(hint: str | None) -> str | None:
    if not hint:
        return None
    m = re.search(r"use '([^']+)'", hint, re.IGNORECASE)
    return m.group(1) if m else None


def requires_teleporter(command: str) -> bool:
    """Return True for commands handled by the carried teleporter object trigger."""
    c = command.strip().lower()
    return c == "recall" or c == "teleport" or c.startswith("teleport ")


def guard_teleporter_command(session, command: str, fallback_hint_cmd: str | None = None) -> str | None:
    """Return a replacement command if `command` needs a teleporter the session lacks."""
    if getattr(session, "has_teleporter", False) or not requires_teleporter(command):
        return None
    if fallback_hint_cmd and not requires_teleporter(fallback_hint_cmd):
        return fallback_hint_cmd
    return "look"


def translate_llm_command(command: str) -> str | None:
    """Translate natural-language verbs from the LLM into real tbaMUD commands."""
    c = command.strip()
    if not c:
        return None
    words = c.lower().split()
    if words[0] != "talk":
        return None
    rest = words[1:]
    while rest and rest[0] in ("to", "with", "at"):
        rest = rest[1:]
    translated = "look" if not rest else f"look {' '.join(rest)}"
    return translated if translated != c.lower() else None


_BARE_ARG_REQUIRED_COMMANDS = frozenset({"eat", "drink", "fill", "taste"})
_UNSUPPORTED_COMMAND_PREFIXES = frozenset({"search", "attack", "clean", "leave"})
_PLACEHOLDER_TARGETS = frozenset({"something", "nothing", "someone", "anyone"})
_GET_ALL_CONTAINERS = frozenset({
    "corpse", "bag", "chest", "sack", "pack", "pouch", "box", "crate", "barrel", "trunk", "container", "backpack",
})
_VALID_SINGLE_WORD_COMMANDS = frozenset({
    "look", "l", "score", "sc", "inventory", "inv", "i", "equipment", "eq",
    "wait", "rest", "sleep", "wake", "stand", "sit", "flee", "recall", "kick",
    "practice", "prac", "toggle", "list", "exits", "who", "help", "quit", "save",
    "news", "recover", "enter", "scan", "bash", "rescue", "assist", "hide",
    "sneak", "train", "gain", "balance", "where", "time", "weather", "commands",
    "levels", "wimpy", "brief", "compact", "autoloot", "autogold", "autosac",
    "autoexit", "autoexits", "map",
})


def _is_invalid_command(command: str, session=None) -> bool:
    c = command.strip().lower()
    if not c:
        return True
    words = c.split()
    return (
        "?" in c
        or "->" in c
        or (c.endswith((".", "!")) and words[0] not in ("say", "emote"))
        or c.startswith("you ")
        or (len(words) == 1 and words[0] in _BARE_ARG_REQUIRED_COMMANDS)
        or (len(words) == 1 and words[0] not in DIR_ALIASES and words[0] not in _VALID_SINGLE_WORD_COMMANDS)
        or words[0] in _UNSUPPORTED_COMMAND_PREFIXES
        or (len(words) >= 2 and words[0] in ("kill", "consider") and words[1] in _PLACEHOLDER_TARGETS)
        or (len(words) >= 2 and words[0] == "kill" and is_protected_npc(" ".join(words[1:]), session))
        or (len(words) >= 3 and words[0] == "look" and words[1] not in ("in", "at", "on"))
        or (len(words) >= 3 and words[0] == "get" and words[1] == "all" and words[2] not in _GET_ALL_CONTAINERS)
        or (len(words) >= 3 and words[0] == "get" and words[1] in ("gold", "coin", "coins") and words[2] in ("gold", "coin", "coins"))
        or (words[0] == "kick" and session is not None and not is_in_combat(getattr(session, "last_output", "")) and bool(re.search(r"dead!\s+r\.i\.p\.", getattr(session, "last_output", "").lower())))
    )


def guard_redundant_look(session, command: str, fallback_hint_cmd: str | None = None) -> str | None:
    """Block repeated `look <npc>` when that NPC was already inspected and a hint move exists."""
    words = command.strip().lower().split()
    if len(words) != 2 or words[0] != "look":
        return None
    target = words[1]
    looked = getattr(session, "_looked_npcs", ())
    last_cmd = getattr(session, "last_command", "").strip().lower()
    if target not in looked and last_cmd != f"look {target}":
        return None
    fallback = (fallback_hint_cmd or "").strip()
    if fallback and fallback.lower() != f"look {target}":
        return fallback
    return None


def guard_failed_command(session, command: str, fallback_hint_cmd: str | None = None) -> str | None:
    """Block repeating a command already recorded as failed in the current room."""
    c = command.strip().lower()
    memory = getattr(session, "memory", None)
    room = getattr(session, "current_room", None)
    if not c or not memory or not room:
        return None
    if hasattr(memory, "effective_failed_commands"):
        failed = memory.effective_failed_commands(room)
    else:
        failed = memory.data.get("rooms", {}).get(room, {}).get("failed", [])
    failed_low = {str(f).strip().lower() for f in failed}
    if c not in failed_low:
        return None
    fallback = (fallback_hint_cmd or "").strip()
    if fallback and fallback.lower() not in failed_low and fallback.lower() != c:
        return fallback
    return "look"


def guard_invalid_command(session, command: str, fallback_hint_cmd: str | None = None) -> str | None:
    """Return a replacement for malformed/unsupported LLM commands (bare eat/drink, search)."""
    if not _is_invalid_command(command, session):
        return None
    fallback = (fallback_hint_cmd or "").strip()
    if fallback and not _is_invalid_command(fallback, session):
        return fallback
    return "look"


_CONSUMPTION_VERBS = {
    "thirst": frozenset({"drink", "fill"}),
    "hunger": frozenset({"eat", "taste"}),
}


def _is_unneeded_consumption(session, command: str) -> bool:
    words = command.strip().lower().split()
    if not words:
        return False
    verb = words[0]
    if verb in _CONSUMPTION_VERBS["thirst"]:
        return not getattr(session, "thirsty", False)
    if verb in _CONSUMPTION_VERBS["hunger"]:
        return not getattr(session, "hungry", False)
    return False


def guard_invalid_move(session, command: str, fallback_hint_cmd: str | None = None) -> str | None:
    """Replace a bare move that is not a known exit of the current room."""
    words = command.strip().lower().split()
    if len(words) != 1:
        return None
    direction = DIR_ALIASES.get(words[0])
    if not direction:
        return None
    memory = getattr(session, "memory", None)
    room = getattr(session, "current_room", None)
    if not memory or not room or getattr(session, "light_out", False):
        return None
    info = memory.data.get("rooms", {}).get(room)
    if not info:
        return None
    exits = [
        DIR_ALIASES.get(str(e).strip().lower(), str(e).strip().lower())
        for e in info.get("exits", [])
    ]
    exits = [e for e in exits if e in DIR_ALIASES.values()]
    if not exits or direction in exits:
        return None
    fallback_words = (fallback_hint_cmd or "").strip().lower().split()
    if len(fallback_words) == 1:
        fb_dir = DIR_ALIASES.get(fallback_words[0])
        if fb_dir in exits:
            return fallback_hint_cmd
    reqs = session._satisfied_edge_reqs() if hasattr(session, "_satisfied_edge_reqs") else set()
    failed_items = (
        memory.effective_failed_commands(room, satisfied_reqs=reqs)
        if hasattr(memory, "effective_failed_commands")
        else info.get("failed", [])
    )
    failed_dirs = {
        DIR_ALIASES.get(str(f).strip().lower(), str(f).strip().lower())
        for f in failed_items
    }
    candidates = [e for e in exits if e not in failed_dirs] or exits
    last_dir = getattr(session, "last_move_dir", "")
    rev = REVERSE_DIR.get(last_dir)
    preferred = [e for e in candidates if e != rev] or candidates
    return preferred[0]


def guard_unneeded_consumption(session, command: str, fallback_hint_cmd: str | None = None) -> str | None:
    """Block eat/drink/fill/taste when the matching need is not active."""
    if not _is_unneeded_consumption(session, command):
        return None
    fallback = (fallback_hint_cmd or "").strip()
    if fallback and not _is_unneeded_consumption(session, fallback):
        return fallback
    return "look"


_LEADING_ANSI_SEQ_RE = re.compile(r"^\s*((?:\x1b\[[0-9;]+m)+)")
_ANSI_MOB_CODES = {"33", "93"}    # yellow (tbaMUD CCYEL, act.informative.c:408)
_ANSI_OBJ_CODES = {"32", "92"}    # green  (tbaMUD CCGRN, act.informative.c:103,211)
_ANSI_STRIP_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")


def resolve_guardrail_command(
    session: Any,
    hint_line: str | None,
    hint_cmd: str | None,
    *,
    hint_only: bool = False,
) -> tuple[str, str] | None:
    """Return `(command, thought)` if deterministic guardrail or hint-only applies."""
    if hint_cmd is None:
        return None
    guardrail = (
        hint_cmd in ("flee", "wake", "stand", "recall", "recover", "sac corpse", "get coins", "toggle", "autoloot", "autogold", "autosac")
        or hint_cmd.lower().startswith(("consider ", "open ", "unlock ", "goto ", "remove "))
        or (hint_line or "").startswith(("Follow path ->", "Dark & ", "Equip better ", "Spare light in bag ->", "Stunned (0 HP) ->", "Worthless "))
        or (getattr(session, "position", "standing") != "standing" and hint_cmd in ("wait", "score"))
    )
    if not guardrail and not hint_only:
        return None
    tag_prefix = "guardrail" if guardrail and not hint_only else "hint-only"
    return hint_cmd, f"({tag_prefix}: {hint_line})"


def apply_post_llm_guards(
    session: Any,
    cmd: str,
    thought: str,
    note: str,
    hint_cmd: str | None,
) -> tuple[str, str, str]:
    """Run deterministic translation and safety guards on an LLM-proposed command."""
    if (translated := translate_llm_command(cmd)) is not None:
        if (red := guard_redundant_look(session, translated, hint_cmd)) is not None:
            return red, f"(blocked redundant look: {cmd}; {thought})", ""
        return translated, f"(translated natural cmd: {cmd}; {thought})", ""
    guards = (
        ("blocked teleporter cmd", guard_teleporter_command),
        ("blocked invalid cmd", guard_invalid_command),
        ("blocked invalid move", guard_invalid_move),
        ("blocked failed cmd", guard_failed_command),
        ("blocked unneeded consumption", guard_unneeded_consumption),
        ("blocked redundant look", guard_redundant_look),
    )
    for label, guard_fn in guards:
        if (blocked := guard_fn(session, cmd, hint_cmd)) is not None:
            return blocked, f"({label}: {cmd}; {thought})", ""
    return cmd, thought, note
