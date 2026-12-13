# Agent evaluation

Source output: `sample_5.csv`  
Cases scored: 5  
Verdicts: 5 PASS / 0 FAIL

Checks per case:

1. **Evidence** - the agent called `get_case_dossier`, `inspect_creatives`
   and `verify_plan`, the trace completed, and evidence refs are present.
2. **Reasoning** - funded placements have decision metrics, secondary
   `meets_limit` agrees with the reported value, video creative advice
   carries a timestamp, and comparisons state findings / decision rules.
3. **Decision** - deterministic verifier: header, budget math, eligible
   scopes, campaign-only ads, spend and capacity caps, secondary limit.

## Verdicts

| case_id | verdict | tools called | verify_plan | notes |
| --- | --- | --- | --- | --- |
| case_01 | PASS | get_case_dossier, inspect_creatives, verify_plan | pass | all checks passed |
| case_02 | PASS | get_case_dossier, inspect_creatives, verify_plan | pass | all checks passed |
| case_03 | PASS | get_case_dossier, inspect_creatives, verify_plan, verify_plan | pass | all checks passed |
| case_04 | PASS | get_case_dossier, inspect_creatives, verify_plan | pass | all checks passed |
| case_05 | PASS | get_case_dossier, inspect_creatives, verify_plan | pass | all checks passed |
