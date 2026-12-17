# Choosing a control on Omarchy

Research snapshot, 2026-12-16. See [the hosted results](MILESTONE-1.md)
for actual cost, latency and selection errors. No local models were deployed.

## First experiment

Try [OpenRouter Decisions](https://openrouter.ai/docs/guides/features/decisions)
with `baseten/elephant-1` for development. Compare `baseten/bison-1` for
accuracy and `baseten/joey-1` for size. All three have downloadable weights.
Freefall's [Jev adapter](../src/freefall/decide/jev.py) already forwards a
model ID to that endpoint and reads choice probabilities. Confirm the response
for each model before relying on it. Keep the existing safety checks unchanged.

Use synthetic or public examples. Send just the requested target and a short
list of labeled options with role, state and relevant context. Include an
explicit "none of these" option. Keep the mapping to real controls on the
desktop. For example, two rows may have an Export button. If the planner names
one row, choose its button. If it omits the row, defer. Repeat with the rows
swapped to test whether position changed the answer.

## Shortlist

The [Artificial Analysis Decision Index v2.1](https://artificialanalysis.ai/evaluations/artificial-analysis-decision-index?decision-index-category=open-weights-vs-proprietary)
combines several tasks. Test desktop accuracy separately.
Time is a weighted average of benchmark medians. Mammoth
appears when the model selection is expanded. Joey has no entry in this snapshot.

| Open model and weights | Index | Time | USD per million input tokens | Approx. BF16 weights alone |
|---|---:|---:|---:|---:|
| [Bison 31B](https://huggingface.co/baselabs/bison-1) | 76 | 154 ms | 0.10 | 58–61 GiB |
| [Mammoth 27B](https://huggingface.co/baselabs/mammoth-1) | 71 | 106 ms | 0.10 | 51 GiB |
| [Decider v1.3](https://huggingface.co/perplexity-ai/pplx-decider-v1.3) | 70 | 289 ms | 0.02 | 49 GiB |
| [Elephant 9B](https://huggingface.co/baselabs/elephant-1) | 66 | 79 ms | 0.035 | 17.5 GiB |
| [Nemotron 3.5 Decision 8B](https://huggingface.co/nvidia/NVIDIA-Nemotron-3.5-Decision-8B-BF16) | 66 | 98 ms | 0.042 | 15.8 GiB |
| [Decider Flash v1.3](https://huggingface.co/perplexity-ai/pplx-decider-flash-v1.3) | 64 | 178 ms | 0.01 | 8.5 GiB |
| [Joey 2B](https://huggingface.co/baselabs/joey-1) | — | — | 0.01 | 5.1 GiB |

Prices from [Baseten](https://www.baseten.co/pricing/),
[Perplexity](https://docs.perplexity.ai/docs/getting-started/pricing#decisions-api-pricing)
and [DeepInfra](https://deepinfra.com/pricing). DeepInfra serves the NVFP4
Nemotron variant. The local column assumes two bytes per parameter and excludes
runtime memory. The [OpenRouter catalogue](https://openrouter.ai/api/v1/models?output_modalities=decisions)
also listed free variants of both Perplexity models and Nemotron. Record the
actual route, version, billed tokens and elapsed time for each experiment.

At 1,000 billed input tokens per decision, 300 cases on each of Elephant,
Bison and Joey would cost about $0.044 in total for the picker. This excludes
the planner. See the [evaluation plan](PLAN.md) for how to compare them.

## Local options after the evaluation

- On a 24 GiB GPU host, try Elephant on one available 24 GiB RTX 3090. Nemotron
  BF16 is a second candidate. The larger models need a runtime that can split
  weights across cards or a tested quantized version. Four cards do not give a
  single process one contiguous 96 GiB allocation.
- On a 12 GiB GPU host, try Joey or Decider Flash if the 12 GiB RTX 3080 Ti has
  room alongside existing services. Check free memory again before scheduling.
- Repeat the held-out cases and latency measurements after changing hardware,
  precision or serving software. Keep [localdive's Deem-4B and stock Qwen](https://github.com/EschatiaLabs/localdive/blob/main/docs/models.md)
  as optional comparisons if the first group leaves a gap.
