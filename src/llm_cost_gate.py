"""Offline cost and retry gate for normalized LLM traces."""

import json
import os
import re
import sys
from collections import defaultdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from tempfile import NamedTemporaryFile

# USD per million tokens: uncached input, output, cached input.
RATES = {
    "gpt-4o": ("2.50", "10", "1.25"),
    "gpt-4o-mini": ("0.15", "0.60", "0.075"),
    "gpt-4.1": ("2", "8", "0.50"),
    "gpt-4.1-mini": ("0.40", "1.60", "0.10"),
    "claude-3-5-sonnet-latest": ("3", "15", "0.30"),
    "claude-sonnet-4-20250514": ("3", "15", "0.30"),
    "gemini-2.5-flash": ("0.30", "2.50", "0.03"),
    "gemini-2.5-pro": ("1.25", "10", "0.125"),
}


def number(value):
    try:
        n = Decimal(str(value))
    except InvalidOperation:
        raise ValueError("expected a number") from None
    if not n.is_finite() or n < 0 or n > 10**18:
        raise ValueError("expected a finite nonnegative number up to 1e18")
    return n


def count(value):
    if type(value) is not int or not 0 <= value <= 10**18:
        raise ValueError("expected a nonnegative integer up to 1e18")
    return value


def load(path):
    text = Path(path).read_text(encoding="utf-8-sig")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        data = [json.loads(line) for line in text.splitlines() if line.strip()]
    if isinstance(data, dict):
        data = [data]
    if (
        not isinstance(data, list)
        or not data
        or not all(isinstance(r, dict) for r in data)
    ):
        raise ValueError("expected one or more trace objects")
    return data


def pricing(path=None):
    rates = {model: tuple(map(Decimal, row)) for model, row in RATES.items()}
    if path:
        custom = json.loads(
            Path(path).read_text(encoding="utf-8-sig"), parse_float=Decimal
        )
        if not isinstance(custom, dict):
            raise ValueError("expected pricing object")
        for model, row in custom.items():
            if not isinstance(row, dict) or not {"input", "output"} <= row.keys():
                raise ValueError("pricing requires input and output per million")
            rates[model] = tuple(
                map(
                    number,
                    (row["input"], row["output"], row.get("cached", row["input"])),
                )
            )
    return rates


def failed(status):
    code = str(status).lower()
    if code in ("ok", "success", "succeeded"):
        return False
    if code in ("error", "failed", "failure", "timeout", "rate_limited", "retry"):
        return True
    if re.fullmatch("[1-5][0-9]{2}", code):
        return not code.startswith("2")
    raise ValueError("unsupported status")


def percentiles(values):
    values.sort()
    return {
        f"p{p}": values[(len(values) * p - 1) // 100] if values else None
        for p in (50, 95)
    }


def analyze(rows, rates, cost_limit=None, retry_limit=Decimal("0.15"), token_limit=0):
    models = defaultdict(lambda: defaultdict(int))
    tokens, latency = [], []
    previous = {}
    anonymous = None
    retries = 0
    for i, row in enumerate(rows, 1):
        model = row.get("model")
        if (
            not isinstance(model, str)
            or not re.fullmatch(r"[a-zA-Z0-9._:/@+-]{1,160}", model)
            or model not in rates
        ):
            raise ValueError(f"row {i}: invalid or unpriced model; check pricing-file")
        inp, out = count(row.get("input_tokens")), count(row.get("output_tokens"))
        cached = count(row.get("cached_tokens", 0))
        if cached > inp:
            raise ValueError(f"row {i}: cached_tokens exceeds input_tokens")
        if "latency_ms" in row:
            latency.append(float(number(row["latency_ms"])))
        a, b, c = rates[model]
        cost = ((inp - cached) * a + out * b + cached * c) / 1_000_000
        tokens.append(inp + out)
        stats = models[model]
        for key, value in {
            "calls": 1,
            "input_tokens": inp,
            "output_tokens": out,
            "cached_tokens": cached,
            "cost_usd": cost,
        }.items():
            stats[key] += value

        rid = row.get("request_id")
        if rid is not None and (not isinstance(rid, str) or not rid.strip()):
            raise ValueError(f"row {i}: invalid request_id")
        attempt = count(row.get("attempt", 1))
        if not attempt:
            raise ValueError("attempt is one-based")
        failure = failed(row.get("status", "ok"))
        prior = previous.get(rid) if rid else anonymous
        if (
            prior
            and not rid
            and (prior[0] != model or ("attempt" in row and attempt == 1))
        ):
            prior = None
        if prior or attempt > 1:
            retries += 1
            stats["retries"] += 1
        # Attribute waste to the failed call, not its potentially successful replacement.
        if prior and prior[3]:
            wasted = models[prior[0]]
            wasted["wasted_calls"] += 1
            wasted["wasted_tokens"] += prior[1]
            wasted["waste_usd"] += prior[2]
        current = (model, inp + out, cost, failure)
        anonymous = current if not rid and failure else None
        if rid:
            previous[rid] = current

    total = sum(s["cost_usd"] for s in models.values())
    waste = sum(s["waste_usd"] for s in models.values())
    ratio = Decimal(retries) / len(rows)
    distribution = percentiles(tokens)
    checks = {}
    for key, actual, limit in [
        ("total-cost-usd", total, cost_limit),
        ("retry-ratio", ratio, retry_limit),
        ("p95-tokens-per-call", distribution["p95"], token_limit or None),
    ]:
        status = "off" if limit is None else ("fail" if actual > limit else "pass")
        checks[key] = {"actual": actual, "limit": limit, "status": status}
    for stats in models.values():
        for key in ("retries", "wasted_calls", "wasted_tokens", "waste_usd"):
            stats.setdefault(key, 0)
    return {
        "status": "fail"
        if any(c["status"] == "fail" for c in checks.values())
        else "pass",
        "calls": len(rows),
        "total_cost_usd": total,
        "retries": retries,
        "retry_ratio": ratio,
        "retry_waste_usd": waste,
        "retry_waste_tokens": sum(s["wasted_tokens"] for s in models.values()),
        "tokens": distribution,
        "latency_ms": percentiles(latency),
        "models": models,
        "checks": checks,
    }


def summary(report):
    lines = [
        f"## LLM cost gate: {report['status'].upper()}",
        "",
        "| Metric | Actual | Maximum | Status |",
        "|---|---:|---:|---|",
    ]
    for key, check in report["checks"].items():
        limit = check["limit"] if check["limit"] is not None else "—"
        lines.append(f"| {key} | {check['actual']:.9g} | {limit} | {check['status']} |")
    for key in ("tokens", "latency_ms"):
        d = report[key]
        lines.extend(
            [
                "",
                f"{key} p50 / p95: {d['p50']} / {d['p95']}"
                if d["p50"] is not None
                else f"{key}: not recorded",
            ]
        )
    lines.extend(
        [
            "",
            "| Model | Calls | Input | Cached | Output | USD | Retries | Wasted calls | Wasted tokens | Wasted USD |",
            "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for name, s in sorted(report["models"].items()):
        lines.append(
            f"| `{name}` | {s['calls']} | {s['input_tokens']} | {s['cached_tokens']} | {s['output_tokens']} | {s['cost_usd']:.9f} | {s['retries']} | {s['wasted_calls']} | {s['wasted_tokens']} | {s['waste_usd']:.9f} |"
        )
    lines.extend(
        [
            "",
            f"Retry waste: {report['retry_waste_tokens']} tokens (${report['retry_waste_usd']:.9f}).",
            "",
        ]
    )
    return "\n".join(lines)


def main():
    env = os.environ
    try:
        enforce = env.get("ENFORCE", "true").lower()
        retry = number(env.get("MAX_RETRY", "0.15"))
        limit = number(env.get("MAX_TOKENS", "0"))
        if enforce not in ("false", "true") or retry > 1 or limit != int(limit):
            raise ValueError("invalid gate configuration")
        budget = number(env["MAX_COST"]) if env.get("MAX_COST") else None
        report = analyze(
            load(env.get("TRACE_FILE", "")),
            pricing(env.get("PRICING_FILE")),
            budget,
            retry,
            int(limit),
        )
        with NamedTemporaryFile(
            mode="w",
            dir=env.get("RUNNER_TEMP") or ".",
            prefix="llm-cost-",
            suffix=".json",
            delete=False,
        ) as f:
            json.dump(report, f, default=float, indent=2, allow_nan=False)
        outputs = {
            k.replace("_", "-"): report[k]
            for k in ("status", "total_cost_usd", "retry_ratio", "retry_waste_usd")
        }
        outputs["report-path"] = f.name
        if env.get("GITHUB_OUTPUT"):
            with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
                for k, v in outputs.items():
                    print(f"{k}={v}", file=out)
        if env.get("GITHUB_STEP_SUMMARY"):
            with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
                out.write(summary(report))
        print(f"LLM cost gate: {report['status']}; report: {f.name}")
        return int(enforce == "true" and report["status"] == "fail")
    except (OSError, UnicodeError):
        print(
            "Cannot read traces/pricing or write report; check paths and UTF-8.",
            file=sys.stderr,
        )
    except (ValueError, ArithmeticError) as exc:
        print(f"Invalid trace, pricing or configuration: {exc}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
