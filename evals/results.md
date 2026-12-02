# Evaluation Results

Mode: `offline-8-goals`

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
