"""Pluggable behavior skills decoupled from core Telnet/safety harness."""

from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Any

PROTECTED_ITEMS = ("teleporter", "canteen", "danish", "potato", "torch", "lantern")
_SHOP_VENDORS = ("weaponsmith", "armorer", "shopkeeper")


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
    ) -> None:
        self.upgrade_item = upgrade_item
        self.upgrade_price = upgrade_price
        self.reserve_gold = reserve_gold
        self.deposit_threshold = deposit_threshold
        self.keep_on_hand = keep_on_hand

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
            if gold >= self.deposit_threshold and not withdraw_active:
                return f"Bank excess gold -> use 'deposit {gold - self.keep_on_hand}'"

        if "weaponsmith" in ctx.lower and not has_upgrade:
            buy_cmd = f"buy {self.upgrade_item}"
            if gold >= target_total and buy_cmd not in ctx.failed:
                return f"Upgrade weapon -> use '{buy_cmd}'"
        return None


class InventoryCleanupSkill(Skill):
    """Inspect and sell/junk non-protected items when bag_full is set."""

    name = "inventory_cleanup"
    priority = 50

    def hint(self, session: Any, ctx: SkillContext) -> str | None:
        if ctx.in_combat or not getattr(session, "bag_full", False):
            return None
        at_shop = any(v in ctx.lower for v in _SHOP_VENDORS)
        bag_items = getattr(session, "bag_items", [])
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


class SkillRegistry:
    """Ordered registry of skills evaluated by priority."""

    def __init__(self, skills: list[Skill] | None = None) -> None:
        self._skills: list[Skill] = sorted(skills or [], key=lambda s: (s.priority, s.name))

    @property
    def skills(self) -> tuple[Skill, ...]:
        return tuple(self._skills)

    def register(self, skill: Skill) -> None:
        self._skills = sorted([*self._skills, skill], key=lambda s: (s.priority, s.name))

    def first_hint(self, session: Any, ctx: SkillContext) -> str | None:
        for skill in self._skills:
            hint = skill.hint(session, ctx)
            if hint:
                return hint
        return None


DEFAULT_SKILLS = SkillRegistry([
    BankingAndUpgradeSkill(),
    InventoryCleanupSkill(),
])
