# ADR-005: Zone-Scoped NPC Protection

- **Date**: 2026-12-24
- **Status**: Accepted

## Context
The mercenary in Midgaard's Dark Alley stands next to Peacekeepers and the Thieves' Guild; attacking it there pulls guards/assist and is effectively a protected city NPC. The same `mercenary` keyword also exists in other zones (e.g. Kaan/Jareth and New Thalos), where it is a valid combat/XP target.

Initial fixes treated `mercenary` as globally protected (`_PROTECTED_NPCS`) and stored its role as `peaceful` globally in `mob_consider`. That fixed the city incident but wrongly suppressed fights against mercenaries outside Midgaard. Global role storage also meant a friendly classification learned in one zone leaked into every other zone with the same mob keyword.

## Decision
Separate **globally protected NPCs** from **zone-scoped protected NPCs**:

- `_PROTECTED_NPCS` keeps universally friendly/service NPC keywords (weaponsmith, baker, shopkeeper, etc.).
- `_ZONE_PROTECTED_NPCS` maps zone names to protected keywords; currently `{"midgaard": ("mercenary",)}`.
- `is_protected_npc(name, session)` resolves the current zone via `MemoryStore.find_zone_card(session.current_room)` and only treats zone-scoped NPCs as protected inside their zone.
- `effective_mob_role(session, target)` ignores stored `peaceful`/`vendor`/`guard` roles for zone-scoped NPCs when outside their protected zone, so `look` can reclassify them (e.g. as `monster`) and they become fightable.
- In the protected zone, `look <npc>` stores `peaceful`; `guard_invalid_command()` blocks `kill <npc>` contextually; safe-XP hints skip the NPC. Outside the zone, stored friendly roles are ignored and reclassification is allowed.
- Add `alley` to the Midgaard zone-card keywords (covering `The Dark Alley`, `The Dark Alley At The Levee`, `The Eastern End Of The Alley`) and merge missing `DEFAULT_ZONE_CARDS` keywords into existing saved zone cards on `MemoryStore` load so older memory files gain the new keyword.

## Alternatives considered
- **Global protected list for `mercenary`**: rejected — blocks valid fights against wild/other-city mercenaries.
- **Hardcode the precise room/area around the Thieves' Guild**: rejected — zone cards are the existing world model layer; hardcoding room names adds brittle special cases.
- **Store roles per room/zone in `mob_consider`**: deferred — a larger schema change. Context filtering at decision time is sufficient for the current single zone-scoped NPC and keeps stored role data simple.

## Consequences
- Callers must pass `session` to `is_protected_npc()` when context matters, and use `effective_mob_role()` instead of raw `get_mob_role()` for combat/NPC decisions.
- A `mercenary` looked at in Midgaard can be stored as `peaceful`, but encountering one outside Midgaard yields `effective_mob_role(...) is None`, triggers `look` reclassification, and allows a safe kill once classified/fought.
- Adding future zone-scoped NPCs is a one-line mapping in `_ZONE_PROTECTED_NPCS`; no prompt hardcoding is needed.
- Matching remains keyword-substring based, consistent with the existing protected-NPC approach.
