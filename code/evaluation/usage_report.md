# Token usage and cost

Run: `sample_5.csv` (5 cases).  
Model providers: Google AI Studio (`google-genai`).  
Rates: gemini-3.5-flash-lite $0.30 input / $2.50 output per 1M tokens;
gemini-3.8-flash $0.75 input / $3.75 output per 1M tokens.

## Calls by stage

| stage | calls |
| --- | --- |
| agent | 21 |

## Per-model breakdown

| model | calls | input tokens | output tokens | thought tokens | cost (USD) |
| --- | --- | --- | --- | --- | --- |
| gemini-3.5-flash-lite | 21 | 320212 | 28579 | 0 | $0.167511 |

## Totals

| metric | value |
| --- | --- |
| model calls | 21 |
| input tokens | 320212 |
| output tokens | 28579 |
| thought tokens | 0 |
| total tokens | 348791 |
| average tokens per request | 69758.2 |
| estimated total cost | $0.167511 |
| estimated cost per request | $0.033502 |
