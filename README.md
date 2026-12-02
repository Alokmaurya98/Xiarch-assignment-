# Autonomous Data Analyst Agent

An autonomous data analyst agent built in Python 3.11+ **without orchestration frameworks** (no LangChain/LangGraph). Given a high-level goal (*"Find a public dataset about {topic}, clean it, analyze it, and report the top insights with charts"*), it decomposes the task into a validated DAG plan, searches and downloads live public datasets, profiles and cleans data inside a constrained Python sandbox, generates statistical findings and charts, verifies that every insight is grounded in real execution output, and renders structured reports (`report.json`, `report.md`, `report.html`) plus a live Rich CLI and FastAPI + vanilla JS Web UI.

![Architecture](docs/architecture.png)

---

## 5-Minute Quickstart

```bash
python -m venv .venv
# Linux/macOS: source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1

pip install -e ".[dev]"
cp .env.example .env
# Edit .env and set NVIDIA_API_KEY (or AGENT_LLM_API_KEY) for Nemotron Ultra
```

Run an analysis via CLI:

```bash
analyst run "Compare global CO2 emissions trends and top emitters"
```

Replay any saved trace offline (zero LLM or network calls):

```bash
analyst replay examples/run2_dead_link_fallback
```

Start the local Web UI (`http://127.0.0.1:8000`):

```bash
analyst ui --port 8000
```

---

## Configuration (`Settings.from_env()`)

| Env Var | Default | Purpose |
|---|---|---|
| `AGENT_LLM_PROVIDER` | `nvidia` | `nvidia` (Nemotron Ultra), `anthropic`, or `openai_compat` |
| `AGENT_LLM_MODEL` | `nvidia/nemotron-3-ultra-550b-a55b` | Model identifier (`claude-3-5-sonnet-latest` for `anthropic`, `gpt-4o-mini` for `openai_compat`) |
| `AGENT_LLM_API_KEY` | `""` | API key (falls back to `NVIDIA_API_KEY`, `ANTHROPIC_API_KEY`, or `OPENAI_API_KEY`) |
| `AGENT_LLM_BASE_URL` | `https://integrate.api.nvidia.com/v1` | Base URL (`https://openrouter.ai/api/v1` also supported for Nemotron Ultra) |
| `AGENT_LLM_THINKING` | `false` | Toggle Nemotron `chat_template_kwargs.enable_thinking` mode |
| `AGENT_LLM_TEMPERATURE` | `0.0` | Sampling temperature (`0.0` deterministic; `1.0` with `top_p=0.95` auto-used if `AGENT_LLM_THINKING=true`) |
| `AGENT_MAX_STEPS` | `30` | Maximum step executions per run |
| `AGENT_MAX_REPLANS` | `2` | Maximum DAG revisions when local recovery fails |
| `AGENT_MAX_CODE_REPAIRS` | `3` | Maximum `REPAIR_CODE` attempts per script |
| `AGENT_MAX_LLM_CALLS` | `30` | Maximum LLM completions per run |
| `AGENT_MAX_WALL_SECONDS` | `300.0` | Wall-clock run timeout (seconds) |
| `AGENT_MAX_DOWNLOAD_MB` | `25.0` | Streaming download size cap (MB) |
| `AGENT_TOOL_TIMEOUT_S` | `30.0` | Per-tool execution timeout (seconds) |
| `AGENT_SANDBOX_TIMEOUT_S` | `30.0` | Subprocess Python execution timeout (seconds) |
| `AGENT_RUNS_DIR` | `runs` | Output directory for run workspaces |

---

## CLI & Web UI

- **`analyst run "<goal>" [--chaos ...] [--model NAME] [--out DIR]`**  
  Prints the validated Plan table before executing step `S1`, streams live Rich trace events (`ERROR_DETECTED` red, `RECOVERY_*` violet, `CHAOS_INJECTED` amber), writes `report.{json,md,html}` + `charts/*.png`, and exits `0` (`completed`), `1` (`partial`), or `2` (`failed`).
- **`analyst replay <run_dir>`**  
  Re-renders `trace.jsonl` and `report.json` offline with no LLM or network calls.
- **`analyst ui [--port 8000]`**  
  Launches the FastAPI + SSE server (`agent/web/server.py`) styled with the Vercel-inspired tokens in `DESIGN.md`. Supports starting runs, viewing live plan revision tabs, expanding tool call payloads, inspecting grounded insights with embedded chart images, and replaying past runs.

---

## Chaos Scenarios (`--chaos`)

Each scenario fires **once** on the first eligible call and emits `CHAOS_INJECTED` so injected faults are clearly distinguishable from organic failures:

| Scenario | Injected Fault | Detection & Recovery |
|---|---|---|
| `dead_link` | First `dataset_fetch` raises `DeadLinkError` (HTTP 404) | Rejects URL, re-runs `SELECT_DATASET` with remaining candidates |
| `timeout` | First `dataset_fetch` stalls past `tool_timeout_s` | `ToolRegistry` raises `TransientError` → jittered backoff retry |
| `bad_encoding` | Rewrites fetched CSV as `latin-1` while claiming `utf-8` | `data_profiler` / fetch re-detects encoding via `charset-normalizer` |
| `code_bug` | Injects `KeyError` into the first sandboxed script | `CodeError` with traceback tail → `REPAIR_CODE` loop fixes script |
| `poisoned_data` | Nulls ~80% of numeric values after fetch | `Verifier.dataset_usable` rejects dataset → falls back to next candidate |
| `ambiguous_goal` | Replaces user goal with `"analyze some data"` | Planner records explicit assumptions in plan and final report |

---

## Tests & Evaluation

Run the full offline test suite, linter, and strict type checker:

```bash
pytest -q && ruff check . && mypy agent
```

Run the evaluation harness (live LLM via `.env`, `--offline` for all 8 goals, or `--from-examples`):

```bash
python evals/run_eval.py --goals evals/goals.yaml --out evals/results.md
python evals/run_eval.py --offline
python evals/run_eval.py --from-examples
```

### Evaluation Summary (`evals/goals.yaml` offline 8-goal baseline)

| Goal ID | Status | Completed | Schema Valid | Grounding Pass Rate | Recoveries | Code Repairs | LLM Calls | Tokens | Est. Cost | Wall (s) |
|---|---|---|---|---|---|---|---|---|---|---|
| `co2_trends` | `completed` | Y | Y | 3/3 (100%) | 0 | 0 | 7 | 2820 | $0.0207 | 6.99 |
| `life_vs_gdp` | `completed` | Y | Y | 3/3 (100%) | 0 | 0 | 7 | 2820 | $0.0207 | 7.54 |
| `population_growth` | `completed` | Y | Y | 3/3 (100%) | 0 | 0 | 7 | 2820 | $0.0207 | 6.13 |
| `co2_per_capita` | `completed` | Y | Y | 3/3 (100%) | 0 | 0 | 7 | 2820 | $0.0207 | 6.28 |
| `niche_unfindable` | `failed` | N | Y | 0/0 (N/A) | 0 | 0 | 3 | 1350 | $0.0108 | 0.43 |
| `vague_goal` | `completed` | Y | Y | 3/3 (100%) | 0 | 0 | 7 | 2820 | $0.0207 | 6.13 |
| `chaos_dead_link` | `completed` | Y | Y | 3/3 (100%) | 1 | 0 | 8 | 3090 | $0.0221 | 6.31 |
| `chaos_code_bug` | `completed` | Y | Y | 3/3 (100%) | 1 | 1 | 8 | 3200 | $0.0233 | 7.70 |

---

## Sample Runs & Architecture Docs

- **Happy path:** [examples/run1_happy_path/transcript.md](examples/run1_happy_path/transcript.md) · [report.md](examples/run1_happy_path/report.md)
- **Dead-link fallback (`--chaos dead_link`):** [examples/run2_dead_link_fallback/transcript.md](examples/run2_dead_link_fallback/transcript.md) · [report.md](examples/run2_dead_link_fallback/report.md)
- **Code repair (`--chaos code_bug`):** [examples/run3_code_repair/transcript.md](examples/run3_code_repair/transcript.md) · [report.md](examples/run3_code_repair/report.md)
- **Replan & honest partial/failed report (`niche_unfindable`):** [examples/run4_replan_partial/transcript.md](examples/run4_replan_partial/transcript.md) · [report.md](examples/run4_replan_partial/report.md)
- **Design write-up (≤ 1 page):** [docs/writeup.md](docs/writeup.md)

---

## Mocks, Assumptions, and Limitations

- **Live data vs. curated catalogs:** `dataset_search` queries the live Data.gov v4 Search API (`https://api.gsa.gov/technology/datagov/v4/search`, replacing Data.gov's retired CKAN `/api/3/action/package_search` endpoint). Because World Bank Indicators and Our World in Data do not provide verified keyword-search endpoints, `agent/tools/catalogs.py` maps keywords to verified indicator codes and chart slugs, while `dataset_fetch` always downloads the actual datasets live.
- **Test mocks & sample-run transparency:** Unit tests never touch the network or a real LLM—they use `FakeLLM`, `respx`, and saved fixtures in `tests/fixtures/`. The baseline `examples/` runs and `evals/results.md` summary above executed live public dataset fetches from Our World in Data and real sandboxed Python cleaning/analysis/charting, paired with deterministic scripted LLM completions (since no API key is bundled with the repository).
- **Sandbox boundary:** `agent/sandbox/` enforces an AST import/call/path allow-list, isolated `python -I`, scrubbed environment variables (no `AGENT_*` or API keys), and memory/timeout limits (POSIX `rlimit` on Linux/macOS; Windows Job Object memory limits + timeout on Windows). It is designed as a guardrail against accidental errors in generated code and is **not** a kernel-level security boundary against adversarial code.
- **Statistical honesty:** Completed reports enforce 100% grounding against `RESULT` lines printed by sandboxed execution; partial or failed runs always emit an honest report detailing limitations.
