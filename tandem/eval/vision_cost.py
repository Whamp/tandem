"""Base-rate comparison for the December 19, 2026 vision replays, excluding subscriptions."""

import fileinput
import json
from collections import defaultdict
from statistics import median

# USD per million uncached input, cached input and output tokens.
# https://fireworks.ai/pricing and https://opencode.ai/inference/go/openai/v1/models
# https://developers.openai.com/api/docs/models/gpt-6.1-terra
RATES = {
    "pi": (1.00, 0.05, 5.00),
    "go": (0.15, 0.003, 0.60),
    "go-fast": (0.30, 0.006, 1.20),
    "standard": (0.15, 0.003, 0.60),
    "flex": (0.075, 0, 0.60),
    "ultrafast": (0.375, 0.0075, 1.50),
}


def estimate(route, usage):
    if route not in RATES:
        return None
    total, cached, output = (usage.get(key) for key in ("input_tokens", "cached_tokens", "output_tokens"))
    if total is None or cached is None or output is None:
        return None
    fresh_rate, cache_rate, output_rate = RATES[route]
    if route == "pi" and total > 272_000:
        fresh_rate *= 2
        cache_rate *= 2
        output_rate *= 1.5
    return ((total - cached) * fresh_rate + cached * cache_rate + output * output_rate) / 1_000_000


if __name__ == "__main__":
    runs = defaultdict(list)
    with fileinput.input() as lines:
        for line in lines:
            row = json.loads(line)
            runs[row["route"], row["model"], row.get("transport"), row.get("image_history")].append(row)
    for (route, model, transport, history), rows in runs.items():
        costs = [estimate(route, r["usage"]) for r in rows]
        usd = None if None in costs else round(sum(costs), 8)
        print(
            json.dumps(
                dict(
                    route=route,
                    model=model,
                    transport=transport,
                    image_history=history,
                    correct=sum(r["correct"] for r in rows),
                    requests=len(rows),
                    median_ms=median(r["ms"] for r in rows),
                    estimated_base_usd=usd,
                )
            )
        )
