"""Tests for the Codex cost estimate, called without a run."""

import json
from pathlib import Path

import pytest

from workgraph.harness.codex import _estimate_cost_usd


@pytest.mark.parametrize(
    ("auth_mode", "cost"),
    [("chatgpt", 0.0244), ("apikey", 0.0294), (None, 0.0294)],
    ids=["chatgpt", "apikey", "no auth file"],
)
def test_codex_cache_writes_are_priced_by_the_login(
    home: Path, auth_mode: str | None, cost: float
) -> None:
    if auth_mode is not None:
        auth_file = home / ".codex" / "auth.json"
        auth_file.parent.mkdir()
        auth_file.write_text(json.dumps({"auth_mode": auth_mode}))
    usage = {"input_tokens": 3_000, "cached_input_tokens": 1_000, "cache_write_input_tokens": 1_000}
    assert _estimate_cost_usd("gpt-5.6-sol", {**usage, "output_tokens": 1_000}) == pytest.approx(
        cost
    )


@pytest.mark.parametrize(
    ("mount_auth_mode", "home_auth_mode", "cost"),
    [("chatgpt", "apikey", 0.0244), ("apikey", "chatgpt", 0.0294), (None, "chatgpt", 0.0294)],
    ids=["chatgpt", "apikey", "no auth file"],
)
def test_codex_cache_writes_are_priced_by_the_login_in_the_home_mount_source(
    tmp_path: Path, home: Path, mount_auth_mode: str | None, home_auth_mode: str, cost: float
) -> None:
    home_auth_file = home / ".codex" / "auth.json"
    home_auth_file.parent.mkdir()
    home_auth_file.write_text(json.dumps({"auth_mode": home_auth_mode}))
    home_mount_source = tmp_path / "codex-home"
    home_mount_source.mkdir()
    if mount_auth_mode is not None:
        (home_mount_source / "auth.json").write_text(json.dumps({"auth_mode": mount_auth_mode}))
    usage = {
        "input_tokens": 3_000,
        "cached_input_tokens": 1_000,
        "cache_write_input_tokens": 1_000,
        "output_tokens": 1_000,
    }
    assert _estimate_cost_usd("gpt-5.6-sol", usage, home_mount_source) == pytest.approx(cost)


def test_codex_rates_cover_pro_cached_input() -> None:
    cached_only = {"input_tokens": 1_000_000, "cached_input_tokens": 1_000_000, "output_tokens": 0}
    assert _estimate_cost_usd("gpt-5.5-pro", cached_only) == 30.0


@pytest.mark.parametrize(
    ("model", "cost"),
    [
        ("gpt-6.2-sol", 16.60),
        ("gpt-6.2-astra", 66.40),
        ("gpt-6.1-sol", 16.60),
        ("gpt-6.1-terra", 8.30),
    ],
)
def test_codex_gpt_6_models_have_rates(model: str, cost: float) -> None:
    usage = {
        "input_tokens": 4_000_000,
        "cached_input_tokens": 1_000_000,
        "cache_write_input_tokens": 1_000_000,
        "output_tokens": 1_000_000,
    }
    assert _estimate_cost_usd(model, usage) == pytest.approx(cost)


@pytest.mark.parametrize(
    ("alias", "cost"),
    [
        ("gpt-5.6", 33.40),
        ("gpt-daybreak-blue-latest", 33.40),
        ("gpt-daybreak-red-latest", 116.875),
    ],
)
def test_codex_alias_costs_the_same_as_its_model(alias: str, cost: float) -> None:
    usage = {
        "input_tokens": 4_000_000,
        "cached_input_tokens": 1_000_000,
        "cache_write_input_tokens": 1_000_000,
        "output_tokens": 1_000_000,
    }
    assert _estimate_cost_usd(alias, usage) == pytest.approx(cost)


@pytest.mark.parametrize(
    ("model", "usage"),
    [
        ("unknown-model", {"input_tokens": 100, "output_tokens": 10}),
        ("gpt-5.4", None),
        ("gpt-5.4", {"output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": "many", "output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": -1, "output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": 10, "cached_input_tokens": 20, "output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": float("inf"), "output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": float("nan"), "output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": 10**400, "output_tokens": 10}),
        ("gpt-5.4", {"input_tokens": 1e308, "output_tokens": 10}),
    ],
    ids=[
        "unknown model",
        "no usage",
        "missing count",
        "non-numeric",
        "negative",
        "over-cached",
        "infinite count",
        "NaN count",
        "400-digit count",
        "infinite estimate",
    ],
)
def test_codex_cost_degrades_to_zero(model: str, usage: object) -> None:
    assert _estimate_cost_usd(model, usage) == 0.0
