# Analysis Report (20261202-160524-2332)

**Status:** `completed`  
**Duration:** 7.60s

## 1. Goal and assumptions

**Goal:** Analyze CO2 emissions per capita and recent trends across countries.

- Using verified public datasets from Our World in Data / World Bank / Data.gov
- Exclude aggregate regions without ISO-3 codes to prevent double-counting.

## 2. Dataset

- **Title:** CO2 emissions per capita (Our World in Data)
- **Source:** owid
- **URL:** https://ourworldindata.org/grapher/co-emissions-per-capita.csv?v=1&csvType=full&useColumnShortNames=false
- **License:** CC BY 4.0
- **Shape:** 15740 rows x 4 columns
- **Why chosen:** Direct tabular OWID CSV with Entity, Code, Year dimensions.
- **Rejected candidates:**
  - `https://ourworldindata.org/grapher/annual-co2-emissions-per-country.csv?v=1&csvType=full&useColumnShortNames=false`: Injected dead link fault (HTTP 404) for https://ourworldindata.org/grapher/annual-co2-emissions-per-country.csv?v=1&csvType=full&useColumnShortNames=false

## 3. Cleaning log

- `raw_rows=27238`
- `filtered to ISO-3 countries >=1950, rows=15740`
- `final_shape=(15740, 4)`

## 4. Insights

### I1: 4.51 — grounded ✓ (`E2`)

In 2025, the cross-country mean value was 4.51.

![I1](charts/distribution_latest.png)

Caveats: Unweighted mean across reporting countries.

### I2: Qatar — grounded ✓ (`E2`)

The highest reporting country in 2025 was Qatar.

![I2](charts/top10_latest.png)

Caveats: Reflects territorial reporting.

### I3: 31.47 — grounded ✓ (`E2`)

The top-ranking country reached 31.47 in 2025.

![I3](charts/trend_over_time.png)

Caveats: Observational historical series.


## 5. Execution summary

- **Tools used:** dataset_search, dataset_fetch, data_profiler, python_executor
- **Usage:** steps=13, retries=0, replans=0, llm_calls=8, tokens=2670+1495, est_cost=$0.0304, duration=7.60s

| Step | Error | Strategy | Attempt | Outcome | Detail |
|---|---|---|---|---|---|
| S4 | `dead_link` | `dataset_fallback` | 1 | ✓ | Switched candidate to CO2 emissions per capita (Our World in Data) (https://ourworldindata.org/grapher/co-emissions-per-capita.csv?v=1&csvType=full&useColumnShortNames=false). |

## 6. Limitations and confidence

- Observational dataset analysis: observed associations do not establish causation.
