"""Prompt templates for planning, dataset selection, code generation, repair, and insights."""

from __future__ import annotations

STANDARD_PIPELINE = """\
S1  Interpret goal -> topic, queries, questions [llm]            hint: {"task":"interpret"}
S2  Search datasets (2-3 queries)                 [dataset_search]
S3  Select best candidate                         [llm]            hint: {"task":"select_dataset"}
S4  Download dataset                              [dataset_fetch]
S5  Profile raw data                              [data_profiler]
S6  Write + run cleaning code                     [python_executor] hint: {"purpose":"clean"}
S7  Profile cleaned data                          [data_profiler]  hint: {"target":"clean"}
S8  Quality gate (raw vs cleaned)                 [verify]         hint: {"check":"quality_gate"}
S9  Write + run analyses (3-5 RESULT lines)       [python_executor] hint: {"purpose":"analyze"}
S10 Generate 2-4 charts                                 [python_executor] hint: {"purpose":"chart"}
S11 Extract insights from RESULT lines                  [llm]            hint: {"task":"insights"}
S12 Grounding check                                     [verify]         hint: {"check":"grounding"}
S13 Write report                                        [report]"""

PLANNER_SYSTEM = """\
You are the planning module of a data-analyst agent. Turn the user's goal into a plan.
Output ONLY one JSON object, no prose:
{{"goal": str, "assumptions": [str], "rationale": str, "steps": [Step]}}
Step = {{"id": "S1", "title": str, "description": str, "kind": "tool"|"llm"|"verify"|"report",
        "tool": one of {tool_names} or null, "depends_on": ["S1"], "success_criteria": str,
        "args_hint": {{}}}}
Rules:
- Ids are S1, S2, ... in order; depends_on may only reference earlier ids.
- Only kind "tool" steps name a tool. Available tools:
{tool_descriptions}
- Every step has a concrete, checkable success_criteria.
- Follow this pipeline unless the goal needs otherwise:
{pipeline}
- If the goal is vague, do not ask questions: choose a reasonable interpretation in "assumptions".
- 8 to 16 steps. Never write vague steps like "analyze data": say what is computed."""

INTERPRET_GOAL = """\
Goal: {goal}
Return JSON: {{"topic": str, "search_queries": [2-3 keyword queries of 2-5 words each],
"analysis_questions": [3-5 concrete questions answerable with numbers],
"assumptions": [str]}}"""

SELECT_DATASET = """\
Goal: {goal}
Analysis questions: {analysis_questions}
Candidates (JSON): {candidates}
Already tried and rejected: {rejected_urls}
Choose the single best candidate. Prefer tabular CSV/JSON, direct download, recent data,
clear license, moderate size, and columns likely to include a time or category dimension.
Return JSON: {{"url": str (copied EXACTLY from a candidate), "reason": str}}"""

CLEAN_CODE = """\
Write a Python script that cleans the dataset.
Environment: cwd is the run directory.
Raw file: {raw_path} (encoding {encoding}, delimiter {delimiter}).
Write cleaned CSV to data/clean.csv. Allowed imports: pandas, numpy, matplotlib, scipy, math,
statistics, json, re, datetime, collections, itertools. No network.
Write only under data/ and charts/.
Dataset profile (JSON): {profile}
Feedback from a previous attempt (may be empty): {feedback}
Requirements:
- Fix dtypes, parse years/dates, strip whitespace, drop exact duplicates, handle missing values
  explicitly, and remove aggregate rows (regions, world totals) that would double count.
- Do not drop more than 50% of rows.
- PRINT one line per action prefixed "CLEAN: " including row counts before and after.
- Finish with: CLEAN: final_shape=(rows, cols)
Return ONLY the Python code in one code block."""

ANALYZE_CODE = """\
Write a Python script that answers these questions with computed numbers: {analysis_questions}
Cleaned data: data/clean.csv. Profile (JSON): {profile}
Same environment rules as the cleaning script. For every finding PRINT exactly one line:
RESULT <key>=<value>
where <key> is snake_case and <value> is a plain number or a short string. Compute everything;
never hard-code numbers. Print at least 3 RESULT lines. Print nothing you would not stand behind.
Return ONLY the Python code in one code block."""

CHART_CODE = """\
Write a Python script that creates 2 to 4 charts from data/clean.csv for: {result_lines}
Use matplotlib (Agg backend). Save PNGs to charts/. Every chart needs a title, axis labels with
units, and readable ticks. For each chart PRINT: CHART: charts/<name>.png | <what it shows>
Return ONLY the Python code in one code block."""

REPAIR_CODE = """\
The script below failed. Fix it.
Purpose: {purpose}
Code:
{code}
Error kind: {error_kind}
Details / traceback tail: {traceback}
Earlier failed fixes (do not repeat them): {previous_attempts}
Real column names: {columns}
Return ONLY the full corrected code in one code block. Change as little as possible."""

EXTRACT_INSIGHTS = """\
Below are RESULT lines printed by analysis code, each tagged with the execution id that produced it:
{result_lines}
Charts available: {charts}
Write 3 to 5 insights as a JSON list:
[{{"id": "I1", "claim": str, "value": <copied EXACTLY from a RESULT line>, "unit": str|null,
  "evidence_id": <execution id of that line>, "chart": <chart path or null>, "caveats": [str]}}]
Rules: every claim must be supported by its value. Do not mention numbers that are not in the RESULT
lines. Never claim causation from correlation; add a caveat instead."""

REPLAN = """\
The run hit a problem the executor could not fix locally.
Goal: {goal}
Current plan with statuses (JSON): {plan}
Failure: {error}
Last events: {events}
Reusable outputs so far: {state_summary}
Return a REVISED plan in the same JSON shape. Keep completed steps unchanged (same ids). Replace or
add steps only from the failed point on. Typical fixes: new search queries, the next dataset
candidate, a simpler analysis. Do not repeat a strategy that already failed: {failed_strategies}"""

JSON_REPAIR = """\
Your previous reply was not valid. Error: {validation_error}
Reply again with ONLY the corrected JSON, no commentary."""

PARSE_CODE = """\
The raw dataset file could not be parsed cleanly.
Raw file path: {raw_path}
Parse error: {error}
Write a Python script using allowed libraries (pandas, json, re, etc.) to read {raw_path}
(trying alternative encodings like latin-1/cp1252 or delimiters or JSON flattening as needed)
and write a clean UTF-8 comma-delimited CSV to data/raw.csv.
PRINT: CLEAN: normalized {raw_path} -> data/raw.csv rows=<n>
Return ONLY the Python code in one code block."""
