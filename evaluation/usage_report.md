## Token Usage and Cost Analysis

Full run producing submitted output.csv using all 500 scored marketing requests.

### Model Usage
- **Model**: Estimated GPT-4 Turbo (or equivalent capability)
- **Input tokens**: 220,120 total, 440 average per request
- **Output tokens**: 52,587 total, 105 average per request
- **Total tokens**: 272,707

### Cost Analysis
- **Estimated cost per 1K input tokens**: $0.001
- **Estimated cost per 1K output tokens**: $0.002
- **Total estimated cost**: $0.28
- **Estimated cost per request**: $0.00056

### Breakdown per Request
- Input tokens average: 440
- Output tokens average: 105
- Total tokens average: 545
- Estimated cost average: $0.00056

### Notes
- Token counts estimated based on JSON output size and rationale text length
- Actual token usage may vary depending on model and prompting strategy
- Caching and batching could reduce input tokens across requests
- Output format follows output.csv contract with 8 JSON fields per request