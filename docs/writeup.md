# Autonomous Data Analyst Agent — Architecture & Design Write-Up

## 1. Design Decisions

1. **Hand-rolled orchestration loop (no framework):** Instead of adopting LangChain or LangGraph, the agent implements an explicit `Planner -> Executor -> Verifier -> Replanner` state machine (`agent/planner.py`, `agent/executor.py`, `agent/verifier.py`, `agent/replanner.py`). Every transition, retry, and fallback is deterministic, inspectable, and unit-tested without framework magic.
2. **Typed error taxonomy driving recovery:** Tools never raise uncaught exceptions to callers; `ToolRegistry.call` normalizes failures into `ToolResult` with 13 `ErrorKind` categories (`agent/errors.py`) mapped to explicit recovery strategies (`RETRY_BACKOFF`, `DATASET_FALLBACK`, `CODE_REPAIR`, `QUALITY_GATE_REPAIR`, `REASK_LLM`, `ABORT_PARTIAL`).
3. **Hard grounding & honesty invariants:** Numerical findings are extracted strictly from sandboxed `RESULT key=value` stdout lines (`agent/verifier.py`). `Report` validation (`agent/schemas.py`) forbids `status="completed"` if any insight is ungrounded or missing, and requires explicit `limitations` on `partial` or `failed` runs.
4. **Unified JSONL event stream:** Both the Rich CLI (`agent/render.py`, `analyst replay`) and the FastAPI + SSE Web UI (`agent/web/server.py`) consume the same append-only `runs/<id>/trace.jsonl` `TraceEvent` stream. Live monitoring and offline replay use identical rendering logic.
5. **Dual-layer dataset discovery:** Live keyword search queries Data.gov's v4 Catalog API (`api.gsa.gov/technology/datagov/v4/search`), paired with verified curated catalogs for World Bank Indicators and Our World in Data (`agent/tools/catalogs.py`) whose datasets are always fetched live (`agent/tools/dataset_fetch.py`).

## 2. Known Limitations

1. **Sandbox is not a security boundary:** `agent/sandbox/` combines an AST import/call/path guard with `python -I`, scrubbed environment variables, and OS limits (POSIX `rlimit` or Windows Job Objects), which prevents accidental damage from LLM-generated scripts but is not hardened against adversarial kernel or interpreter escapes.
2. **LLM nondeterminism & schema drift:** Even at `temperature=0`, weaker models can emit malformed JSON or subtly wrong column names; `complete_structured` repairs once and `REPAIR_CODE` iterates up to `max_code_repairs`, but severe model drift still exhausts budgets into `PARTIAL` reports.
3. **Catalog & search coverage:** Because World Bank and OWID lack keyword search APIs, coverage outside Data.gov depends on the verified curated catalog (`catalogs.py`) and English-language queries.
4. **Statistical scope:** Analyses summarize observational tabular data; correlation checks do not establish causality, and complex multi-table joins across heterogeneous sources are out of scope.

## 3. With More Time

- **Containerized sandbox:** Execute generated scripts inside rootless Docker/gVisor or Firecracker microVMs with read-only mounts and zero host network namespace.
- **Multi-dataset joins & parallel DAG steps:** Execute independent search/profiling branches concurrently and join complementary indicators (e.g., World Bank GDP + OWID CO2).
- **Human-labeled eval benchmark & cost routing:** Add gold-standard reference answers to `evals/goals.yaml` and route lightweight steps (goal interpretation, JSON repair) to smaller models.
- **Persistent catalog discovery:** Periodically refresh and validate World Bank / OWID indicator indexes automatically.
