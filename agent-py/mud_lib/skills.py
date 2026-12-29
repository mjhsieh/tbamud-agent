"""Pluggable behavior skills decoupled from core Telnet/safety harness."""

from __future__ import annotations

from dataclasses import dataclass
import json
import pathlib
import re
from typing import Any

from mud_lib.parser import DIR_ALIASES, REVERSE_DIR, is_in_combat

AGENT_DIR = pathlib.Path(__file__).resolve().parent.parent
SKILLS_DIR = AGENT_DIR / "skills"

_DEFAULT_PROTECTED_ITEMS = ("teleporter", "canteen", "danish", "potato", "meat", "bread", "ration", "torch", "lantern", "jar")
_DEFAULT_SHOP_VENDORS = ("weaponsmith", "armorer", "shopkeeper")
_DEFAULT_SHOP_TYPE_ITEMS: dict[str, list[str]] = {
    "weaponsmith": ["WEAPON"],
    "weapon shop": ["WEAPON"],
    "armorer": ["ARMOR"],
    "armory": ["ARMOR"],
    "general store": ["LIGHT", "CONTAINER"],
    "shopkeeper": ["LIGHT", "CONTAINER"],
    "magic shop": ["SCROLL", "POTION", "WAND", "STAFF"],
}
_DEFAULT_SELLABLE_WEAPON_KEYWORDS = ("warhammer", "hammer", "sword", "dagger", "mace", "club", "axe", "spear", "staff", "bow")
_DEFAULT_EDIBLE_KEYWORDS = (
    "danish",
    "potato",
    "bread",
    "meat",
    "venison",
    "ration",
    "pie",
    "mushroom",
    "apple",
    "berry",
    "steak",
    "cake",
    "cheese",
)


def load_world_config(skills_dir: pathlib.Path = SKILLS_DIR) -> dict[str, Any]:
    """Load world-specific item/NPC/zone tables from `skills/world_config.json`."""
    path = skills_dir / "world_config.json"
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


_WORLD_CFG = load_world_config()
PROTECTED_ITEMS = tuple(_WORLD_CFG.get("protected_items", _DEFAULT_PROTECTED_ITEMS))
_SHOP_VENDORS = tuple(_WORLD_CFG.get("shop_vendors", _DEFAULT_SHOP_VENDORS))
_SHOP_TYPE_ITEMS: dict[str, tuple[str, ...]] = {
    k.lower(): tuple(v)
    for k, v in (_WORLD_CFG.get("shop_type_items") or _DEFAULT_SHOP_TYPE_ITEMS).items()
}
_SELLABLE_WEAPON_KEYWORDS = tuple(_WORLD_CFG.get("sellable_weapon_keywords", _DEFAULT_SELLABLE_WEAPON_KEYWORDS))
_EDIBLE_KEYWORDS = tuple(_WORLD_CFG.get("edible_keywords", _DEFAULT_EDIBLE_KEYWORDS))


def _find_edible_keyword(inv_text: str) -> str | None:
    low = inv_text.lower()
    for kw in _EDIBLE_KEYWORDS:
        if kw in low:
            return kw
    return None


def is_protected_item(name: str) -> bool:
    """Return True if an inventory item should never be sold or junked."""
    low = name.lower()
    return any(tok in low for tok in PROTECTED_ITEMS)


@dataclass(frozen=True)
class SkillContext:
    """Read-only per-turn snapshot passed to skills."""

    lower: str
    in_combat: bool
    stats: dict[str, Any]
    failed: list[str]


class Skill:
    """Base interface for a prioritized behavior skill."""

    name: str = "skill"
    priority: int = 100

    def hint(self, session: Any, ctx: SkillContext) -> str | None:
        return None


class RecipeSkill(Skill):
    """Declarative JSON-backed skill matching room/text/session predicates."""

    def __init__(self, spec: dict[str, Any]) -> None:
        self.name = str(spec["name"])
        self.priority = int(spec.get("priority", 100))
        self.enabled = bool(spec.get("enabled", True))
        self.in_combat: bool | None = spec.get("in_combat")
        self.room_contains = str(spec.get("room_contains", "")).lower()
        self.text_contains = [str(s).lower() for s in spec.get("text_contains", [])]
        self.text_excludes = [str(s).lower() for s in spec.get("text_excludes", [])]
        self.requires_attr: str | None = spec.get("requires_attr")
        self.or_attr: str | None = spec.get("or_attr")
        self.forbids_attr: str | None = spec.get("forbids_attr")
        self.not_failed = bool(spec.get("not_failed", True))
        self.hint_text = str(spec["hint"])
        m = re.search(r"use '([^']+)'", self.hint_text, re.IGNORECASE)
        self.command = str(spec.get("command") or (m.group(1) if m else "")).strip()

    def hint(self, session: Any, ctx: SkillContext) -> str | None:
        if not self.enabled:
            return None
        if self.in_combat is not None and ctx.in_combat != self.in_combat:
            return None
        if self.requires_attr and not bool(getattr(session, self.requires_attr, False)):
            return None
        if self.forbids_attr and bool(getattr(session, self.forbids_attr, False)):
            return None
        if self.or_attr and bool(getattr(session, self.or_attr, False)):
            if self.not_failed and self.command and self.command in ctx.failed:
                return None
            return self.hint_text
        if self.room_contains and self.room_contains not in (getattr(session, "current_room", "") or "").lower():
            return None
        if self.text_contains and not all(tok in ctx.lower for tok in self.text_contains):
            return None
        if any(tok in ctx.lower for tok in self.text_excludes):
            return None
        if self.not_failed and self.command and self.command in ctx.failed:
            return None
        return self.hint_text


def _dark_escape_hint(session: Any, prefix: str) -> str | None:
    """Suggest a valid escape from a dark trap (recall needs the teleporter)."""
    if getattr(session, "has_teleporter", False):
        return f"{prefix} -> use 'recall'"
    mem = getattr(session, "memory", None)
    room = getattr(session, "current_room", None) or ""
    if mem is None:
        return None
    for target in ("The Temple Square", "The Temple Of Midgaard"):
        if mem.find_path(room, target) is not None:
            return f"{prefix} -> use 'goto {target}'"
    info = mem.data.get("rooms", {}).get(room, {})
    failed = info.get("failed", [])
    for exit_dir in [*info.get("neighbors", {}), *info.get("exits", [])]:
        if exit_dir not in failed:
            return f"{prefix} -> use '{exit_dir}'"
    return None


def _find_spare_light(bag_items: list[str]) -> str | None:
    """Return highest-priority light keyword ('jar' > 'lantern' > 'torch' > 'candle') in `bag_items`."""
    lows = [b.lower() for b in bag_items]
    for kw in ("jar", "lantern", "torch", "candle"):
        if any(kw in b for b in lows):
            return kw
    return None


def _worn_light_kw(session: Any) -> str:
    """Return the keyword of the currently equipped light source (default 'torch')."""
    slot = (getattr(session, "eq_slots", {}) or {}).get("used as light", {})
    return slot.get("kw") or "torch"


class LightManagementSkill(Skill):
    """Handle dark rooms, burned-out light swaps, and General Store restock."""

    name = "light_management"
    priority = 10

    def hint(self, session: Any, ctx: SkillContext) -> str | None:
        bag_items = getattr(session, "bag_items", [])
        spare_light = _find_spare_light(bag_items)
        worn_light = _worn_light_kw(session)
        no_light_msg = bool(
            re.search(r"do(?:n't| not)(?: seem to)? have a (?:torch|lantern|jar|candle)", ctx.lower)
            or "already using a light" in ctx.lower
        )
        if getattr(session, "light_out", False) and (
            "it is pitch black" in ctx.lower
            or "alas, you cannot go that way" in ctx.lower
            or no_light_msg
        ):
            if int(getattr(session, "_dark_backouts", 0)) >= 3 or "alas, you cannot go that way" in ctx.lower:
                return _dark_escape_hint(session, "Dark & stuck")
            if "already using a light" in ctx.lower and spare_light and f"remove {worn_light}" not in ctx.failed:
                return f"Light burned out -> use 'remove {worn_light}'"
            if no_light_msg:
                move_dir = getattr(session, "last_move_dir", "") or DIR_ALIASES.get(session.last_command.lower(), "")
                rev = REVERSE_DIR.get(move_dir)
                if rev:
                    return f"Dark & no torch -> back out via '{rev}'"
                return _dark_escape_hint(session, "No torch in bag")
            return f"Pitch black -> use 'hold {spare_light or 'torch'}'"
        if getattr(session, "need_light_swap", False) and "it is pitch black" not in ctx.lower:
            if session.last_command.lower().startswith("remove "):
                return f"Light burned out -> use 'hold {spare_light or 'torch'}'"
            return f"Light burned out -> use 'remove {worn_light}'"
        if getattr(session, "need_light_buy", False) and "it is pitch black" not in ctx.lower:
            if session.memory and session._has_mapped_room("general store") and getattr(session, "gold", 0) >= 15:
                return "Out of light -> use 'recover'"
        eq_slots = getattr(session, "eq_slots", {}) or {}
        if not ctx.in_combat and getattr(session, "eq_checked", False) and spare_light is not None:
            if "used as light" not in eq_slots and f"hold {spare_light}" not in ctx.failed:
                return f"Spare light in bag -> use 'hold {spare_light}'"
            if worn_light in ("torch", "candle") and spare_light in ("jar", "lantern") and f"remove {worn_light}" not in ctx.failed:
                return f"Permanent light in bag -> use 'remove {worn_light}'"
        return None

    def restock_light(self, session: Any) -> str | None:
        """Equip a spare torch/lantern or buy one at General Store."""
        if not (session.light_out or session.need_light_buy):
            return None
        spare = _find_spare_light(getattr(session, "bag_items", [])) or "torch"
        if session.light_out:
            session.act(f"hold {spare}")
            lower_out = session.last_output.lower()
            need_store = "don't" in lower_out or "do not" in lower_out
        else:
            need_store = True
        if not need_store:
            return f"hold {spare}"
        arrived, _ = session._goto_target("General Store")
        if not arrived and session.current_room is None:
            session.act("recall")
            if session.current_room is not None:
                arrived, _ = session._goto_target("General Store")
        if not arrived:
            session.need_light_buy = False
            return None
        light_item = "lantern" if session.gold >= 106 else "torch"
        session.act(f"buy {light_item}")
        session.act(f"hold {light_item}")
        if "already using a light" in session.last_output.lower():
            session.act("remove torch")
            if "not using" in session.last_output.lower() or "don't" in session.last_output.lower():
                session.act("remove lantern")
            session.act(f"hold {light_item}")
        session.need_light_buy = False
        return f"general store -> buy {light_item} -> hold {light_item}"


class AutoToggleSkill(Skill):
    """Check `toggle` once and enable AutoLoot, AutoGold, and AutoSac if OFF."""

    name = "auto_toggle"
    priority = 15

    def hint(self, session: Any, ctx: SkillContext) -> str | None:
        if ctx.in_combat or not getattr(session, "_toggles_pending", False):
            return None
        if not getattr(session, "toggles_checked", False):
            if "toggle" not in ctx.failed:
                return "Check auto-toggles -> use 'toggle'"
            return None
        if not getattr(session, "auto_loot", False) and "autoloot" not in ctx.failed:
            return "Enable AutoLoot -> use 'autoloot'"
        if not getattr(session, "auto_gold", False) and "autogold" not in ctx.failed:
            return "Enable AutoGold -> use 'autogold'"
        if not getattr(session, "auto_sac", False) and "autosac" not in ctx.failed:
            return "Enable AutoSac -> use 'autosac'"
        return None


class CorpseAndPracticeSkill(Skill):
    """Loot/sacrifice corpses, pick up teleporters, and practice on level-up."""

    name = "corpse_and_practice"
    priority = 20

    def hint(self, session: Any, ctx: SkillContext) -> str | None:
        if 'labeled "teleporter"' in ctx.lower and not getattr(session, "has_teleporter", False):
            return "Useful item -> use 'get teleporter'"
        unlooted = int(getattr(session, "unlooted_corpses", 0) or 0)
        loot_done = bool(getattr(session, "corpse_loot_done", False))
        auto_loot = bool(getattr(session, "auto_loot", False))
        if unlooted > 0 or (not auto_loot and "r.i.p." in ctx.lower and not loot_done):
            return "Loot corpse -> use 'get all corpse'"
        empty_corpses = int(getattr(session, "empty_corpses", 0) or 0)
        sac_done = bool(getattr(session, "corpse_sac_done", False))
        if empty_corpses > 0 or ("the corpse of" in ctx.lower and "seems to be empty" in ctx.lower and not sac_done):
            return "Clean up empty corpse -> use 'sac corpse'"
        if getattr(session, "practice_pending", False) and "guildmaster" in ctx.lower:
            return "Leveled up! -> use 'practice'"
        return None


class PostDeathRecoverySkill(Skill):
    """Rebuild teleporter, bank pocket gold, and starter weapon after death or empty gear."""

    name = "post_death_recovery"
    priority = 38

    def hint(self, session: Any, ctx: SkillContext) -> str | None:
        if ctx.in_combat:
            return None
        needs_rebuild = getattr(session, "needs_post_death_recovery", None)
        if not callable(needs_rebuild) or not needs_rebuild():
            return None
        reqs = session._satisfied_edge_reqs() if hasattr(session, "_satisfied_edge_reqs") else set()
        room = getattr(session, "current_room", None) or ""
        gold = int(getattr(session, "gold", 0) or ctx.stats.get("gold", 0) or 0)

        if not getattr(session, "has_teleporter", False) and not getattr(session, "_post_death_teleporter_checked", False):
            if not room.startswith("The Reading Room") and session.memory:
                cmd = "goto The Reading Room"
                if cmd not in ctx.failed and session.memory.find_path(room, "The Reading Room", satisfied_reqs=reqs) is not None:
                    return f"Post-death rebuild: check teleporter -> use '{cmd}'"
        if not getattr(session, "has_teleporter", False) and "travelling saleswoman" in ctx.lower and gold >= 10:
            if "buy teleporter" not in ctx.failed:
                return "Post-death rebuild: buy teleporter -> use 'buy teleporter'"

        bank_checked = bool(getattr(session, "_post_death_bank_checked", False)) or bool(getattr(session, "_bank_checked_empty", False))
        if "automatic teller machine" in ctx.lower and not bank_checked and gold < 60:
            if "balance" not in ctx.failed:
                return "Post-death rebuild: check bank -> use 'balance'"

        if not getattr(session, "has_wielded_weapon", False):
            bag = getattr(session, "bag_items", []) or []
            for kw in ("sword", "dagger"):
                if any(kw in item.lower() for item in bag) and f"wield {kw}" not in ctx.failed:
                    return f"Equip starter weapon -> use 'wield {kw}'"
            if gold >= 30:
                if "weaponsmith" in ctx.lower:
                    if gold < 821 and "buy dagger" not in ctx.failed:
                        return "Post-death rebuild: buy starter weapon -> use 'buy dagger'"
                elif session.memory and "goto The Weapon Shop" not in ctx.failed:
                    if session.memory.find_path(room, "The Weapon Shop", satisfied_reqs=reqs) is not None:
                        return "Post-death rebuild: buy weapon -> use 'goto The Weapon Shop'"

        if not bank_checked and gold < 60 and not room.startswith("The Temple Of Midgaard") and session.memory:
            cmd = "goto The Temple Of Midgaard"
            if cmd not in ctx.failed and session.memory.find_path(room, "The Temple Of Midgaard", satisfied_reqs=reqs) is not None:
                return f"Post-death rebuild: check ATM -> use '{cmd}'"
        return None


class BankingAndUpgradeSkill(Skill):
    """Deposit excess gold at ATMs and withdraw/buy configured weapon upgrade."""

    name = "banking_and_upgrade"
    priority = 40

    def __init__(
        self,
        upgrade_item: str = "long sword",
        upgrade_price: int = 791,
        reserve_gold: int = 30,
        deposit_threshold: int = 200,
        keep_on_hand: int = 100,
        pocket_min: int = 30,
        pocket_target: int = 100,
    ) -> None:
        self.upgrade_item = upgrade_item
        self.upgrade_price = upgrade_price
        self.reserve_gold = reserve_gold
        self.deposit_threshold = deposit_threshold
        self.keep_on_hand = keep_on_hand
        self.pocket_min = pocket_min
        self.pocket_target = pocket_target

    def hint(self, session: Any, ctx: SkillContext) -> str | None:
        if ctx.in_combat:
            return None
        gold = int(getattr(session, "gold", 0) or ctx.stats.get("gold", 0) or 0)
        bank_gold = int(getattr(session, "bank_gold", 0) or 0)
        has_upgrade = bool(getattr(session, "has_long_sword", False))
        target_total = self.upgrade_price + self.reserve_gold
        withdraw_active = bool(getattr(session, "_upgrade_withdraw_active", False))

        if "automatic teller machine" in ctx.lower:
            if not has_upgrade and bank_gold > 0 and gold < target_total and (gold + bank_gold) >= target_total and not withdraw_active:
                need_amt = target_total - gold
                return f"Upgrade ready ({gold + bank_gold}g) -> use 'withdraw {need_amt}'"
            if gold < self.pocket_min and bank_gold > 0:
                need_amt = min(bank_gold, self.pocket_target - gold)
                return f"Low pocket gold ({gold}g) -> use 'withdraw {need_amt}'"
            if gold >= self.deposit_threshold and not withdraw_active:
                return f"Bank excess gold -> use 'deposit {gold - self.keep_on_hand}'"

        if "weaponsmith" in ctx.lower and not has_upgrade:
            buy_cmd = f"buy {self.upgrade_item}"
            if gold >= target_total and buy_cmd not in ctx.failed:
                return f"Upgrade weapon -> use '{buy_cmd}'"
        return None


_ARMOR_GEAR_KEYWORDS = (
    "vest", "armor", "helm", "helmet", "cap", "boots", "gloves", "shield",
    "sleeves", "leggings", "cloak", "belt", "ring", "bracer",
)
_WEAR_FLAG_TO_SLOT: dict[str, str] = {
    "HEAD": "worn on head",
    "BODY": "worn on body",
    "ARMS": "worn on arms",
    "LEGS": "worn on legs",
    "FEET": "worn on feet",
    "HANDS": "worn on hands",
    "SHIELD": "worn as shield",
    "ABOUT": "worn about body",
    "WAIST": "worn about waist",
    "WRIST": "worn around wrist",
    "NECK": "worn around neck",
    "FINGER": "worn on finger",
    "WIELD": "wielded",
    "HOLD": "held",
}


class InventoryCleanupSkill(Skill):
    """Equip looted gear, compare/identify/sell spare gear at shops, and clear full bags."""

    name = "inventory_cleanup"
    priority = 50

    def hint(self, session: Any, ctx: SkillContext) -> str | None:
        if ctx.in_combat:
            return None
        if any("gold coin" in item.lower() for item in getattr(session, "room_items", [])) and "get coins" not in ctx.failed:
            return "Gold on ground -> use 'get coins'"
        for kw in getattr(session, "worthless_items", []):
            if not is_protected_item(kw) and f"sac {kw}" not in ctx.failed:
                return f"Worthless spare gear -> use 'sac {kw}'"
        if getattr(session, "loot_equip_pending", False) and "wear all" not in ctx.failed:
            return "Looted gear -> use 'wear all'"
        bag_items = getattr(session, "bag_items", [])
        if getattr(session, "eq_checked", False) and not getattr(session, "has_wielded_weapon", False):
            for kw in ("sword", "mace", "dagger", "axe", "club"):
                if any(kw in item.lower() for item in bag_items) and f"wield {kw}" not in ctx.failed:
                    return f"No wielded weapon -> use 'wield {kw}'"
        eq_items = getattr(session, "eq_items", [])
        if (
            getattr(session, "eq_checked", False)
            and len(eq_items) <= 2
            and not getattr(session, "_wear_all_checked", False)
            and not session.last_command.lower().startswith("remove ")
            and "wear all" not in ctx.failed
            and any(any(ak in item.lower() for ak in _ARMOR_GEAR_KEYWORDS) for item in bag_items)
        ):
            return "Wear carried gear -> use 'wear all'"
        at_shop = any(v in ctx.lower for v in _SHOP_VENDORS)
        bag_full = bool(getattr(session, "bag_full", False))
        identified = getattr(session, "identified_items", {}) or {}
        item_values = getattr(session, "item_values", {}) or {}
        room_low = (getattr(session, "current_room", None) or "").lower()
        shop_types: set[str] = set()
        for key, types in _SHOP_TYPE_ITEMS.items():
            if key in ctx.lower or key in room_low:
                shop_types.update(types)
        scroll_kw = "scroll" if any("scroll" in b.lower() and "identify" in b.lower() for b in bag_items) else None
        if not bag_full:
            if not at_shop and scroll_kw is None:
                if (
                    session.memory is not None
                    and not session.hungry
                    and not session.thirsty
                    and not session._needs_rest(ctx.stats)
                ):
                    spare_armors = [
                        b for b in bag_items
                        if not is_protected_item(b) and any(ak in b.lower() for ak in _ARMOR_GEAR_KEYWORDS)
                    ]
                    spare_weapons = [
                        b for b in bag_items
                        if not is_protected_item(b)
                        and ("long sword" not in b.lower() or getattr(session, "has_long_sword", False))
                        and any(wk in b.lower() for wk in _SELLABLE_WEAPON_KEYWORDS)
                    ]
                    if len(spare_armors) + len(spare_weapons) >= 4:
                        if len(spare_armors) >= len(spare_weapons) and session._has_mapped_room("the armory") and "goto The Armory" not in ctx.failed:
                            return "Trim inventory -> use 'goto The Armory'"
                        if spare_weapons and session._has_mapped_room("the weapon shop") and "goto The Weapon Shop" not in ctx.failed:
                            return "Trim inventory -> use 'goto The Weapon Shop'"
                return None
            wielded_kw: str | None = None
            for eq_ln in getattr(session, "eq_items", []) or []:
                if "<wielded>" in eq_ln.lower():
                    eq_item = re.sub(r"\s*\.\..*$", "", eq_ln.split(">", 1)[-1]).strip().lower()
                    eq_words = re.findall(r"[a-z]+", eq_item)
                    if eq_words:
                        wielded_kw = eq_words[-1]
                    break
            for item_name in bag_items:
                low_item = item_name.lower()
                if is_protected_item(item_name):
                    continue
                if "long sword" in low_item and not getattr(session, "has_long_sword", False):
                    continue
                is_weapon = any(wk in low_item for wk in _SELLABLE_WEAPON_KEYWORDS) and "ARMOR" not in shop_types
                is_armor = any(ak in low_item for ak in _ARMOR_GEAR_KEYWORDS) and "WEAPON" not in shop_types
                if not (is_weapon or is_armor):
                    continue
                words = re.findall(r"[a-z]+", low_item)
                if not words:
                    continue
                kw = words[-1]
                if kw not in identified and scroll_kw and f"recite {scroll_kw} {kw}" not in ctx.failed:
                    return f"Identify carried gear -> use 'recite {scroll_kw} {kw}'"
                if is_weapon and kw in identified:
                    if wielded_kw and wielded_kw != kw and wielded_kw in identified:
                        bag_dmg = float(identified.get(kw, {}).get("avg_dmg", 0) or 0)
                        worn_dmg = float(identified.get(wielded_kw, {}).get("avg_dmg", 0) or 0)
                        if bag_dmg > worn_dmg and f"remove {wielded_kw}" not in ctx.failed:
                            return f"Stronger weapon ({bag_dmg}>{worn_dmg}) -> use 'remove {wielded_kw}'"
                    elif not wielded_kw and not getattr(session, "has_wielded_weapon", False) and f"wield {kw}" not in ctx.failed:
                        return f"Equip better weapon -> use 'wield {kw}'"
                if is_armor and kw in identified:
                    eq_slots = getattr(session, "eq_slots", {}) or {}
                    wear_flags = str(identified[kw].get("wear", "")).upper().split()
                    slot_name = next((_WEAR_FLAG_TO_SLOT[f] for f in wear_flags if f in _WEAR_FLAG_TO_SLOT), None)
                    worn_slot = eq_slots.get(slot_name) if slot_name else None
                    if worn_slot is not None and worn_slot.get("kw") and worn_slot["kw"] != kw and worn_slot["kw"] in identified:
                        bag_ac = int(identified.get(kw, {}).get("ac_apply", 0) or 0)
                        worn_ac = int(identified.get(worn_slot["kw"], {}).get("ac_apply", 0) or 0)
                        if bag_ac > worn_ac and f"remove {worn_slot['kw']}" not in ctx.failed:
                            return f"Stronger armor ({bag_ac}>{worn_ac}) -> use 'remove {worn_slot['kw']}'"
                    elif slot_name and worn_slot is None and session.last_command.lower().startswith("remove ") and f"wear {kw}" not in ctx.failed:
                        return f"Equip better armor -> use 'wear {kw}'"
                if not at_shop:
                    continue
                if kw not in item_values and kw not in identified and f"value {kw}" not in ctx.failed:
                    return f"Appraise gear at shop -> use 'value {kw}'"
                if item_values.get(kw) == 0 and f"drop {kw}" not in ctx.failed:
                    return f"Worthless gear (0g) -> use 'drop {kw}'"
                if f"sell {kw}" not in ctx.failed:
                    return f"Extra gear at shop -> use 'sell {kw}'" if not is_weapon else f"Extra weapon at shop -> use 'sell {kw}'"
            return None
        if not bag_items and session.last_command.lower() != "inventory":
            return "Bag full at shop -> use 'inventory'" if at_shop else "Bag full -> use 'inventory'"
        for item_name in bag_items:
            if is_protected_item(item_name):
                continue
            words = re.findall(r"[a-z]+", item_name.lower())
            if not words:
                continue
            kw = words[-1]
            if at_shop and f"sell {kw}" not in ctx.failed:
                return f"Bag full at shop -> use 'sell {kw}'"
            if f"junk {kw}" not in ctx.failed:
                return f"Bag full -> use 'junk {kw}'"
        if session.last_command.lower() != "inventory":
            return "Bag full at shop -> use 'inventory'" if at_shop else "Bag full -> use 'inventory'"
        return None


class NeedsRecoverySkill(Skill):
    """Handle thirst > hunger > rest hints and multi-step recovery execution."""

    name = "needs_recovery"
    priority = 60

    def hint(self, session: Any, ctx: SkillContext) -> str | None:
        if (rec := session._recovery_hint()) is not None:
            if "eat danish" in ctx.failed and session.hungry and not session.thirsty:
                return "No food in bag -> use 'recover'"
            return rec
        if session._needs_rest(ctx.stats):
            mv = ctx.stats.get("mv")
            hp = ctx.stats.get("hp")
            max_hp = ctx.stats.get("max_hp") or getattr(session, "max_hp", None)
            low_hp = hp is not None and (hp <= int(max_hp * 0.55) if max_hp else hp <= 14)
            if not low_hp and mv is not None and mv <= 4:
                return "Low stamina -> use 'recover'"
            return "Low HP -> use 'recover'"
        return None

    def execute(self, session: Any) -> list[str]:
        actions_taken: list[str] = []
        if not is_in_combat(session.last_output) and session._needs_rest():
            if session.position != "sleeping":
                session.act("sleep")
                actions_taken.append("sleep")
            else:
                session.act("wait", debounce=4.0)
                actions_taken.append("wait")
            return actions_taken

        if session.thirsty:
            if session.water_status != "none":
                session.act("drink canteen")
                if not session.thirsty:
                    actions_taken.append("drink canteen")
            if session.thirsty and not session._thirst_blocked():
                arrived, _ = session._goto_target("Temple Square")
                if arrived:
                    session.act("drink fountain")
                    session.act("fill canteen fountain")
                    actions_taken.append("drink fountain + fill canteen")
            session._recover_thirst_failed = session.thirsty
            session._recover_thirst_cooldown = 12 if (session.thirsty and session._has_mapped_room("temple square")) else 0
        else:
            session._recover_thirst_failed = False
            session._recover_thirst_cooldown = 0

        if session.hungry:
            need_bakery = session.food_status == "none"
            if not need_bakery:
                session.act("inventory", debounce=0.3)
                food_kw = _find_edible_keyword(session.last_output) or "danish"
                session.act(f"eat {food_kw}")
                lower_out = session.last_output.lower()
                need_bakery = "you don't seem to have" in lower_out or "you do not see" in lower_out
                if not need_bakery:
                    actions_taken.append(f"eat {food_kw}")
            if need_bakery and not session._hunger_blocked():
                bank_empty = bool(getattr(session, "_bank_checked_empty", False))
                if (
                    session.gold < 15
                    and (session.bank_gold > 0 or not bank_empty)
                    and session._has_mapped_room("temple of midgaard")
                ):
                    atm_arrived, _ = session._goto_target("Temple Of Midgaard")
                    if atm_arrived:
                        if session.bank_gold <= 0:
                            session.act("balance")
                            if session.bank_gold <= 0:
                                session._bank_checked_empty = True
                        if session.bank_gold > 0:
                            amt = min(session.bank_gold, 100 - session.gold)
                            if amt > 0:
                                session.act(f"withdraw {amt}")
                                actions_taken.append(f"atm -> withdraw {amt}")
                arrived, _ = session._goto_target("Bakery")
                if arrived:
                    session.act("buy 2 danish")
                    buy_low = session.last_output.lower()
                    if session.bag_full:
                        actions_taken.append("bakery -> bag full")
                    elif any(m in buy_low for m in ("no money", "cannot afford", "don't have enough")):
                        session.food_status = "none"
                        actions_taken.append("bakery -> no money")
                    else:
                        session.act("eat danish")
                        actions_taken.append("bakery -> buy 2 danish -> eat danish")
            session._recover_hunger_failed = session.hungry
            session._recover_hunger_cooldown = 12 if (session.hungry and session._has_mapped_room("bakery")) else 0
        else:
            session._recover_hunger_failed = False
            session._recover_hunger_cooldown = 0

        if (light_action := LightManagementSkill().restock_light(session)) is not None:
            actions_taken.append(light_action)
        return actions_taken


class SkillRegistry:
    """Ordered registry of skills evaluated by priority."""

    def __init__(self, skills: list[Skill] | None = None) -> None:
        self._skills: list[Skill] = sorted(skills or [], key=lambda s: (s.priority, s.name))

    @property
    def skills(self) -> tuple[Skill, ...]:
        return tuple(self._skills)

    def register(self, skill: Skill) -> None:
        self._skills = sorted([*self._skills, skill], key=lambda s: (s.priority, s.name))

    def first_hint(
        self,
        session: Any,
        ctx: SkillContext,
        min_priority: int | None = None,
        max_priority: int | None = None,
    ) -> str | None:
        for skill in self._skills:
            if min_priority is not None and skill.priority < min_priority:
                continue
            if max_priority is not None and skill.priority > max_priority:
                continue
            hint = skill.hint(session, ctx)
            if hint:
                return hint
        return None


def load_skills_from_dir(skills_dir: pathlib.Path = SKILLS_DIR) -> SkillRegistry:
    """Load declarative JSON recipes + banking config from skills_dir alongside core skills."""
    banking_cfg: dict[str, Any] = {}
    recipes: list[Skill] = []
    if skills_dir.is_dir():
        for path in sorted(skills_dir.glob("*.json")):
            data = json.loads(path.read_text(encoding="utf-8"))
            kind = data.get("kind")
            if kind == "banking_config":
                banking_cfg = {
                    k: v
                    for k, v in data.items()
                    if k in {
                        "upgrade_item", "upgrade_price", "reserve_gold",
                        "deposit_threshold", "keep_on_hand", "pocket_min", "pocket_target",
                    }
                }
            elif kind == "recipes":
                for spec in data.get("recipes", []):
                    recipes.append(RecipeSkill(spec))
            elif kind == "recipe":
                recipes.append(RecipeSkill(data))
    if not recipes:
        recipes.append(CorpseAndPracticeSkill())
    return SkillRegistry([
        LightManagementSkill(),
        AutoToggleSkill(),
        *recipes,
        PostDeathRecoverySkill(),
        BankingAndUpgradeSkill(**banking_cfg),
        InventoryCleanupSkill(),
        NeedsRecoverySkill(),
    ])


DEFAULT_SKILLS = load_skills_from_dir()
