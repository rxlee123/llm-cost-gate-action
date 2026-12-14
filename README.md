# LLM Cost & Retry-Storm Gate

[![CI](https://github.com/rxlee123/llm-cost-gate-action/actions/workflows/ci.yml/badge.svg)](https://github.com/rxlee123/llm-cost-gate-action/actions/workflows/ci.yml) [![Release](https://img.shields.io/github/v/release/rxlee123/llm-cost-gate-action)](https://github.com/rxlee123/llm-cost-gate-action/releases/tag/v1.0.0) [![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)

Catch a more expensive prompt or a retry loop before merging. This MIT GitHub Action reads local traces, estimates spend by model and checks three budgets. The Python 3.12 analyzer uses only the standard library. No provider credentials, prompt text or live API calls are needed.

## Try it

Copy [the example trace](examples/llm-traces.jsonl) to `examples/llm-traces.jsonl` in your repository, or replace that path with a trace produced by your test suite. Save this as `.github/workflows/llm-budget.yml`:

```yaml
name: LLM budget
on: [push, pull_request]
permissions:
  contents: read
jobs:
  budget:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v5
      - uses: rxlee123/llm-cost-gate-action@v1
        id: gate
        with:
          trace-file: examples/llm-traces.jsonl
          max-total-cost-usd: '0.01'
          max-retry-ratio: '0.25'
          max-p95-tokens-per-call: '2500'
      - uses: actions/upload-artifact@v4
        if: always() && steps.gate.outputs.report-path != ''
        with:
          name: llm-cost-report
          path: ${{ steps.gate.outputs.report-path }}
```

### Example Job Summary (excerpt)

**LLM cost gate: PASS**

| Metric | Actual | Maximum | Status |
|---|---:|---:|---|
| total-cost-usd | 0.0076 | 0.01 | pass |
| retry-ratio | 0.25 | 0.25 | pass |
| p95-tokens-per-call | 2500 | 2500 | pass |

Tokens p50 / p95: 1080 / 2500. Latency p50 / p95: 600 / 2500 ms.

| Model | Calls | Input | Cached | Output | USD | Retries | Wasted calls | Wasted tokens | Wasted USD |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `gemini-2.5-flash` | 1 | 1000 | 0 | 80 | 0.0005 | 0 | 0 | 0 | 0 |
| `gpt-4o` | 2 | 2000 | 400 | 200 | 0.0065 | 1 | 1 | 1000 | 0.0025 |
| `gpt-4o-mini` | 1 | 2000 | 0 | 500 | 0.0006 | 0 | 0 | 0 | 0 |

The example passes exactly at the retry limit. Omit `max-retry-ratio` and the same trace fails the default 15% budget.

## Trace format and accounting

Use UTF-8 JSON (object or array) or JSONL, one object per call in chronological order:

```json
{"model":"gpt-4o","input_tokens":1000,"output_tokens":200,"cached_tokens":400,"latency_ms":800,"status":200,"request_id":"a","attempt":2}
```

- Required: `model`, `input_tokens`, `output_tokens`. Token counts are nonnegative integers. Include cached reads in input tokens; `cached_tokens` is a subset, default zero. Supply only billable counts for failed calls. Missing `latency_ms` is excluded from latency statistics. Percentiles use nearest rank; call size is input plus output.
- `status` defaults to `ok`. HTTP 2xx, `ok`, `success`, `succeeded` are successes. Other HTTP codes, `error`, `failed`, `failure`, `timeout`, `rate_limited` and `retry` are failures.
- Reuse a nonempty string `request_id` across attempts of one logical request, not across independent requests. Every repeat or one-based `attempt` above 1 counts as one retry, never twice. Without IDs, a call immediately following an anonymous failure on the same model is inferred to be a retry unless explicitly marked attempt 1. This heuristic can misclassify unrelated calls; use IDs for concurrent workloads.
- Retry ratio = retry calls / all calls. Waste counts each observed failed call followed by a retry, charged to its original model. A terminal failure still adds to total cost, but not waste. Waste is **included** in the total, not added again.

## Inputs and outputs

Only `trace-file` is required. `max-total-cost-usd` defaults to blank (off; zero enforces zero spend), `max-retry-ratio` to `0.15` (range 0–1), `max-p95-tokens-per-call` to `0` (off), and `fail-on-breach` to `true`. Limits are inclusive. Set `fail-on-breach: 'false'` to report violations without failing CI. Invalid input still fails.

`steps.gate.outputs` exposes `status` (`pass` or `fail` even in report-only mode), `total-cost-usd`, `retry-ratio`, `retry-waste-usd` and `report-path` (runner-local JSON file). The report includes per-model totals, percentiles and gate decisions, not request IDs or prompt text.

### Pricing

[Built-in estimates](src/llm_cost_gate.py) cover selected GPT-4o, GPT-4.1, Claude Sonnet and Gemini 2.5 models. They are static, not invoices: context tiers, cache writes, batch discounts and other fees are not modeled. Check your current contract. Unknown models fail rather than silently counting as free.

Set `pricing-file: prices.json` to add or replace exact model names. Prices are USD per million tokens; `cached` defaults to `input`.

```json
{"my-model": {"input": 2.50, "output": 10, "cached": 1.25}}
```

Cost = `((input_tokens - cached_tokens) × input + cached_tokens × cached + output_tokens × output) / 1000000`.

## Local use

```bash
TRACE_FILE=examples/llm-traces.jsonl MAX_RETRY=0.25 python3.12 src/llm_cost_gate.py
# Development only, in a virtual environment:
python -m pip install pytest
python -m pytest -q
```

## Retry-storm audit

Model a retry storm with the free [Retry-Storm Simulator](https://rxlee123.github.io/tools/llm-retry-storm-simulator.html), or run the zero-dependency [llm_retry_audit.py audit CLI](https://gist.github.com/rxlee123/78c0ff33c2f18c1aa8094c0d263766ac).

## Optional resources

The full action is free under [MIT](LICENSE). For additional tooling:

- [$19 LLM Cost & Retry-Storm Profiler Pro Kit](https://rxlee3.gumroad.com/l/qnrdk) — full profiler, circuit-breaker templates and multi-provider pricing tables.
- [$39 RannyX Complete 5-in-1 AI Agent & MCP Engineering Suite](https://rxlee3.gumroad.com/l/qklfjg) — 521 tests, saves $52 versus separate kits.
- [$49 7-in-1 All-Access Suite](https://rxlee3.gumroad.com/l/memccg) — saves $80 compared with buying all seven kits separately.
- [RannyX storefront](https://rxlee123.github.io/)

## Related RannyX Actions & Engineering Guides

- Sibling Actions: [AgentEval CI](https://github.com/rxlee123/agent-eval-action) · [RAG Eval Gate](https://github.com/rxlee123/rag-eval-action) · [MCP Contract Lint](https://github.com/rxlee123/mcp-contract-lint-action)
- Engineering guides: [rxlee123.github.io/#guides](https://rxlee123.github.io/#guides)
- All CI gates: [rxlee123.github.io/#actions](https://rxlee123.github.io/#actions)

## RannyX tools, servers & services

Try [LLM Cost Calculator](https://rxlee123.github.io/tools/llm-cost-calculator.html) or browse the [full seven-tool directory](https://rxlee123.github.io/tools/) — free browser tools with no CDN dependencies.

Paired MCP server: [llm-cost-mcp-server](https://github.com/rxlee123/llm-cost-mcp-server) · Official MCP Registry ID: `io.github.rxlee123/llm-cost-mcp-server`.

Related live Official MCP Registry / GHCR Docker servers: [agent-ci-mcp-server](https://github.com/rxlee123/agent-ci-mcp-server) (`io.github.rxlee123/agent-ci-mcp-server`, `ghcr.io/rxlee123/agent-ci-mcp-server`), [mcp-guard-mcp-server](https://github.com/rxlee123/mcp-guard-mcp-server) (`io.github.rxlee123/mcp-guard-mcp-server`, `ghcr.io/rxlee123/mcp-guard-mcp-server`), and [rag-eval-mcp-server](https://github.com/rxlee123/rag-eval-mcp-server) (`io.github.rxlee123/rag-eval-mcp-server`, `ghcr.io/rxlee123/rag-eval-mcp-server`).

[RannyX Engineering Studio fixed-scope services](https://rxlee123.github.io/#services) · [LLM Cost & Retry-Storm Profiler Pro Kit ($19)](https://rxlee3.gumroad.com/l/qnrdk) · [Complete 5-in-1 Suite ($39)](https://rxlee3.gumroad.com/l/qklfjg).

<!-- RannyX ecosystem links -->


Context packing: [llm_context_pack_audit.py](https://gist.github.com/rxlee123/4a3962216671001a1d60c12f3ebbd478) — stdlib prompt/RAG budget audit.

Before setting a CI threshold, simulate repeated tool calls in the [Agent Tool-Loop Budget Guard](https://rxlee123.github.io/tools/agent-tool-loop-budget-guard.html).

Set spending limits for agent loops with [agent_loop_budget_guard.py](https://gist.github.com/rxlee123/fda7178725326624666e65be56c3cc01).

Tool #20: [LLM Context-Window Packer](https://rxlee123.github.io/tools/llm-context-window-packer.html) — fit prompts, RAG context, and tool output to a model budget.
