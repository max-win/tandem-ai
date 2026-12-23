# Working on Tandem

```bash
uv venv .venv && uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m pytest
app/scripts/test.sh
```

1. **Tests stay offline.** No network and no real input. Use `providers/fake.py`, `decide/fake.py`, `live/fake.py`, `httpx.MockTransport` and made-up frames.
2. **Everything that acts goes through the safety gate** (`safety/gate.py`) and stops on Esc twice.
3. **No telemetry.** Logs are local.
4. **Pin exact versions** for a new dependency and say why it is needed.
5. **No secrets** in code, tests, fixtures or git history.
6. **Prompts stay short.** How a tool works goes in its spec in `live/prompts.py`, once. The prompt says when to use it.
