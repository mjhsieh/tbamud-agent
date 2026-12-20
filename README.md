# MUD Agent (`tbamud` + MCP + `apfel`)

Local tbaMUD server and stdlib-only Python MCP harness for autonomous MUD play with frontier models and Apple's on-device `apfel` CLI.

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

See [docs/README.md](docs/README.md) for architecture notes, reviews, and session handoffs.
