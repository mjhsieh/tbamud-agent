# MUD Agent (`tbamud` + MCP + local language model)

Local tbaMUD server and stdlib-only Python MCP harness for autonomous MUD play with frontier models and a local language model (e.g. Ollama `gemma4:e2b-mlx`).

## Quickstart

1. **Start the tbaMUD server** (`server/compose.yaml` binds `127.0.0.1:4000` with a named volume `tbamud-lib:/opt/tbamud/lib`):
   ```sh
   docker start tbamud
   # or to create/recreate via Colima:
   colima ssh -- docker compose -f ~/Repos/MUD/server/compose.yaml up -d
   ```
2. **Watch the live transcript** (rotates on git version change or 256 KB):
   ```sh
   tail -F agent-py/runs/live.log
   ```
3. **Run unit tests**:
   ```sh
   python3 -m unittest discover -s agent-py -p "test_*.py" -v
   ```
4. **Standalone CLI runner** (optional, without MCP):
   ```sh
   python3 agent-py/mud_agent.py --policy script --turns 10
   ```

## Scope (`tbaMUD` / Midgaard)

This harness is tuned for the pinned local `tbaMUD` world (`server/Dockerfile`) rather than arbitrary MUD servers:
- **World-specific skills & constants**: Midgaard services (`Temple Square` fountain, `The Bakery` danish, `General Store` torch/lantern, `The Temple Of Midgaard` ATM, `The Weapon Shop` `long sword` upgrade at `791g` + `30g` food reserve) and `PROTECTED_ITEMS` (`teleporter`, `canteen`, `danish`, `potato`, `torch`, `lantern`) live in [agent-py/skills/](agent-py/skills/) and [agent-py/mud_lib/skills.py](agent-py/mud_lib/skills.py).
- **Protected NPCs & zones**: Midgaard vendors/guards and starter/mid-level zone cards (`Midgaard`, `Newbie Farm`, `Haon Dor`, `Miden'Nir`, `Midgaard Sewers`) are defined in [agent-py/mud_lib/policy.py](agent-py/mud_lib/policy.py) and [agent-py/mud_lib/memory.py](agent-py/mud_lib/memory.py).

See [docs/README.md](docs/README.md) for architecture notes, reviews, and session handoffs.

## License

BSD 3-Clause License (SPDX: `BSD-3-Clause`). See [LICENSE](LICENSE).
