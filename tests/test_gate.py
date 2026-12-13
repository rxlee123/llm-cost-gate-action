import json
from decimal import Decimal as D
from pathlib import Path

import pytest

from src import llm_cost_gate as gate


def call(**kw):
    return dict({"model": "gpt-4o", "input_tokens": 1000, "output_tokens": 200}, **kw)


def run(*rows, **limits):
    return gate.analyze(rows, gate.pricing(), **limits)


@pytest.mark.parametrize(
    "text,n",
    [("{}", 1), ("\ufeff{}", 1), ("[{},{}]", 2), ("{}\n\n{}", 2), ("[\n{}\n]", 1)],
)
def test_load(tmp_path, text, n):
    p = tmp_path / "trace"
    p.write_text(text, encoding="utf-8")
    assert gate.load(p) == [{}] * n


@pytest.mark.parametrize(
    "text", ["", "null", "1", "[]", "[1]", "[{},null]", "{}\ninvalid", "{}{}"]
)
def test_invalid(tmp_path, text):
    p = tmp_path / "trace"
    p.write_text(text)
    with pytest.raises(ValueError):
        gate.load(p)


@pytest.mark.parametrize(
    "model,cost",
    [
        ("gpt-4o", "0.002625"),
        ("gpt-4o-mini", "0.0001575"),
        ("gpt-4.1", "0.00185"),
        ("gpt-4.1-mini", "0.00037"),
        ("claude-sonnet-4-20250514", "0.002775"),
        ("gemini-2.5-pro", "0.0014375"),
        ("gemini-2.5-flash", "0.0003525"),
    ],
)
def test_prices(model, cost):
    assert run(call(model=model, cached_tokens=500, output_tokens=75))[
        "total_cost_usd"
    ] == D(cost)


@pytest.mark.parametrize(
    "cache,usd", [(None, "0.0014"), (0, "0.0004"), (0.5, "0.0009")]
)
def test_override(tmp_path, cache, usd):
    row = {"input": 1, "output": 2}
    if cache is not None:
        row["cached"] = cache
    p = tmp_path / "rates"
    p.write_text(json.dumps({"gpt-4o": row}))
    prices = gate.pricing(p)
    assert "gpt-4o-mini" in prices
    assert gate.analyze([call(cached_tokens=1000)], prices)["total_cost_usd"] == D(usd)


@pytest.mark.parametrize(
    "bad",
    [
        [],
        {"x": None},
        {"x": {}},
        {"x": {"input": 1, "output": -1}},
        {"x": {"input": "NaN", "output": 2}},
    ],
)
def test_rates_bad(tmp_path, bad):
    p = tmp_path / "rates"
    p.write_text(json.dumps(bad))
    with pytest.raises(ValueError):
        gate.pricing(p)


@pytest.mark.parametrize(
    "kw",
    [
        {"input_tokens": -1},
        {"output_tokens": False},
        {"input_tokens": "3"},
        {"output_tokens": None},
        {"cached_tokens": 1001},
        {"attempt": 0},
        {"attempt": 1.2},
        {"status": "unknown"},
        {"request_id": []},
        {"request_id": " "},
        {"model": "unknown"},
        {"latency_ms": -1},
        {"latency_ms": "Infinity"},
    ],
)
def test_bad_fields(kw):
    with pytest.raises(ValueError):
        run(call(**kw))


@pytest.mark.parametrize(
    "status", [400, 429, "500", "error", "failure", "timeout", "rate_limited", "failed"]
)
def test_storm(status):
    fail = call(status=status)
    r = run(fail, fail, call())
    assert r["retry_ratio"] == D(2) / 3
    assert r["retry_waste_usd"] == D("0.009")
    assert r["retry_waste_tokens"] == 2400
    assert r["models"]["gpt-4o"]["wasted_calls"] == 2


def test_interleaved():
    r = run(
        call(request_id="a", status=500),
        call(request_id="b"),
        call(request_id="a", model="gpt-4o-mini", attempt=2),
    )
    assert r["retries"] == 1
    assert r["models"]["gpt-4o"]["waste_usd"] == D("0.0045")
    assert r["models"]["gpt-4o-mini"]["waste_usd"] == 0


@pytest.mark.parametrize(
    "rows,n",
    [
        ([call(status=500)], 0),
        ([call(), call()], 0),
        ([call(attempt=3)], 1),
        ([call(request_id="a")] * 2, 1),
        ([call(status=500), call(attempt=1)], 0),
        ([call(status=500), call(model="gpt-4o-mini")], 0),
    ],
)
def test_no_waste(rows, n):
    r = run(*rows)
    assert r["retries"] == n and r["retry_waste_usd"] == 0


@pytest.mark.parametrize(
    "n,p50,p95", [(1, 1, 1), (2, 1, 2), (20, 10, 19), (21, 11, 20), (100, 50, 95)]
)
def test_rank(n, p50, p95):
    r = run(
        *(call(input_tokens=i, output_tokens=0, latency_ms=i) for i in range(n, 0, -1))
    )
    assert r["latency_ms"] == r["tokens"] == {"p50": p50, "p95": p95}


@pytest.mark.parametrize(
    "limits,status",
    [
        ({}, "pass"),
        ({"cost_limit": D("0.0045")}, "pass"),
        ({"cost_limit": 0}, "fail"),
        ({"token_limit": 1199}, "fail"),
        ({"token_limit": 1200}, "pass"),
        ({"retry_limit": 0}, "pass"),
    ],
)
def test_limits(limits, status):
    assert run(call(), **limits)["status"] == status


@pytest.fixture
def cli(tmp_path, monkeypatch):
    for k in ("MAX_COST", "MAX_TOKENS", "MAX_RETRY", "PRICING_FILE", "ENFORCE"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("TRACE_FILE", "examples/llm-traces.jsonl")
    monkeypatch.setenv("RUNNER_TEMP", str(tmp_path))
    monkeypatch.setenv("GITHUB_OUTPUT", str(tmp_path / "outputs"))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(tmp_path / "summary"))
    return tmp_path


@pytest.mark.parametrize(
    "ratio,enforce,rc,status",
    [
        ("0.25", "true", 0, "pass"),
        ("0.15", "true", 1, "fail"),
        ("0.15", "false", 0, "fail"),
    ],
)
def test_cli(cli, monkeypatch, ratio, enforce, rc, status):
    monkeypatch.setenv("MAX_RETRY", ratio)
    monkeypatch.setenv("ENFORCE", enforce)
    assert gate.main() == rc
    outputs = dict(
        line.split("=", 1) for line in (cli / "outputs").read_text().splitlines()
    )
    assert outputs["status"] == status
    assert D(outputs["total-cost-usd"]) == D("0.0076")
    assert D(outputs["retry-ratio"]) == D("0.25")
    assert D(outputs["retry-waste-usd"]) == D("0.0025")
    report = json.loads(Path(outputs["report-path"]).read_text())
    assert report["tokens"] == {"p50": 1080, "p95": 2500}
    assert report["status"] == status
    text = (cli / "summary").read_text()
    for item in (
        "Wasted USD",
        "retry-ratio",
        "gpt-4o-mini",
        "latency_ms",
        status.upper(),
    ):
        assert item in text


@pytest.mark.parametrize(
    "key,value",
    [
        ("MAX_COST", "-1"),
        ("MAX_COST", "NaN"),
        ("MAX_TOKENS", "1.5"),
        ("MAX_RETRY", "1.1"),
        ("TRACE_FILE", "absent"),
        ("ENFORCE", "bad"),
        ("PRICING_FILE", "absent"),
    ],
)
def test_config(cli, monkeypatch, key, value):
    monkeypatch.setenv(key, value)
    assert gate.main() == 2
    assert not (cli / "outputs").exists()
