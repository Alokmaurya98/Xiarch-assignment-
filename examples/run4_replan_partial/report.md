# Analysis Report (20261202-160540-6d2a)

**Status:** `failed`  
**Duration:** 2.53s

## 1. Goal and assumptions

**Goal:** Analyze medieval Baltic amber guild prices from 1310 to 1390.

- Using verified public datasets from Our World in Data / World Bank / Data.gov
- Exclude aggregate regions without ISO-3 codes to prevent double-counting.

## 2. Dataset

- No dataset selected or profiled.

## 3. Cleaning log

- No cleaning actions logged.

## 4. Insights

No grounded insights produced.

## 5. Execution summary

- **Tools used:** dataset_search
- **Usage:** steps=3, retries=0, replans=1, llm_calls=3, tokens=840+655, est_cost=$0.0123, duration=2.53s
- **Plan diff (initial vs final):**
  - `~ S2: Search public datasets -> Search broader medieval Baltic trade`
  - `~ S3: Select best dataset -> Write honest partial report`
  - `- S4: Download dataset`
  - `- S5: Profile raw data`
  - `- S6: Clean dataset`
  - `- S7: Profile cleaned data`
  - `- S8: Quality gate`
  - `- S9: Run statistical analysis`
  - `- S10: Generate charts`
  - `- S11: Extract insights`
  - `- S12: Grounding verification`
  - `- S13: Write structured report`

## 6. Limitations and confidence

- Step S2 failed: No dataset candidates found for query 'baltic amber guild prices 1310'.
