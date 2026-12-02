# Rules for AI coding agents working on this repo

- `plan.md` is the spec. Follow it. Implement ONE step at a time, only the step you were asked for.
- Contracts: `agent/schemas.py`, `agent/errors.py`, `agent/config.py` define the interfaces between modules.
  Do not change them without being asked. If a change seems necessary, stop and explain.
- Python 3.11+, type hints everywhere, `mypy --strict` clean, `ruff` clean, line length 100.
- After every change run: `pytest -q && ruff check . && mypy agent`. Report the real output.
- Unit tests never touch the network or a real LLM. Use `FakeLLM` and `respx`.
- Tools never raise to the caller: they return `ToolResult`. Inside tools, raise typed `AgentError` subclasses.
- Never invent API endpoints, field names or library functions. If unsure, say so and write a fixture-based test.
- Never put secrets in code, tests, logs or traces. Read keys only via `Settings`.
- No new dependency without a one-line justification; add it to `pyproject.toml`.
- Keep modules small (< 300 lines). No global mutable state. No framework (no LangChain/LangGraph).
- Do not touch files from earlier steps except to fix a bug the current step uncovered; say what you changed.
- Generated code is untrusted: it only runs through the sandbox.
- UI styling uses only tokens from `DESIGN.md`. Do not invent colors or fonts.
