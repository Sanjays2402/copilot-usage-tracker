"""Tests for in-process collection shared by CLI, GUI, and tray."""

import pytest
from click.testing import CliRunner

from copilot_usage_tracker import cli, sync
from copilot_usage_tracker.appconfig import AppConfig, save_app_config
from copilot_usage_tracker.store import UsageStore
from copilot_usage_tracker.sync import run_collection, summary_line


class FakeClient:
    def __init__(self, settings, audit=None):
        import requests

        self.session = requests.Session()

    def users_day(self, day):
        return [
            {
                "user_id": 1,
                "user_login": "alice",
                "day": day,
                "ai_credits_used": 100.0,
                "user_initiated_interaction_count": 40,
                "loc_added_sum": 500,
            }
        ]

    def entity_day(self, day):
        return [{"ai_credits_used": 100.0}]

    def user_teams_day(self, day):
        return [{"user_id": 1, "day": day, "team_id": 7, "slug": "platform"}]


@pytest.fixture()
def collection_env(monkeypatch, tmp_path):
    monkeypatch.delenv("COPILOT_ENTERPRISE", raising=False)
    monkeypatch.delenv("COPILOT_ORG", raising=False)
    monkeypatch.setenv("COPILOT_DB", str(tmp_path / "test.db"))
    monkeypatch.setattr(sync, "CopilotReportsClient", FakeClient)
    monkeypatch.setattr("copilot_usage_tracker.config.resolve_token", lambda: ("tok", "env"))
    save_app_config(AppConfig(org="acme-corp"))
    yield tmp_path


def test_run_collection_stores_rows(collection_env):
    summary = run_collection("2026-09-08", with_teams=True)
    assert summary["users"] == 1
    assert summary["credits"] == 100.0
    assert summary["usd"] == 1.0
    assert summary["teams"] == 1

    store = UsageStore(collection_env / "test.db")
    assert store.monthly_credits("2026-09", scope="acme-corp") == 100.0
    assert store.monthly_active_users("2026-09", scope="acme-corp") == 1
    teams = store.team_totals("2026-09", scope="acme-corp")
    assert len(teams) == 1 and teams[0]["slug"] == "platform"
    store.close()


def test_run_collection_progress_callback(collection_env):
    messages = []
    run_collection("2026-09-08", progress=messages.append)
    assert messages and messages[-1] == "Done."


def test_summary_line(collection_env):
    summary = run_collection("2026-09-08", with_teams=False)
    line = summary_line(summary)
    assert "2026-09-08" in line and "100 credits" in line


def test_run_collection_refuses_disallowed_scope(collection_env, monkeypatch):
    from copilot_usage_tracker import policy as policy_mod

    real_load = policy_mod.load_policy

    def locked_load(path=None):
        p = real_load(path)
        p.collection.allowed_scopes = ["other-scope"]
        return p

    monkeypatch.setattr(policy_mod, "load_policy", locked_load)
    monkeypatch.setattr(sync, "load_policy", locked_load)
    with pytest.raises(ValueError, match="not in policy.yaml"):
        run_collection("2026-09-08")


def test_run_collection_needs_token(collection_env, monkeypatch):
    from copilot_usage_tracker.auth import TokenNotFoundError

    def _raise():
        raise TokenNotFoundError()

    monkeypatch.setattr("copilot_usage_tracker.config.resolve_token", _raise)
    with pytest.raises(TokenNotFoundError):
        run_collection("2026-09-08")


def test_collect_range_matches_individual_snapshots(collection_env, monkeypatch):
    def snapshots(path):
        store = UsageStore(path)
        try:
            return [
                [tuple(row) for row in store.conn.execute(f"SELECT * FROM {table} ORDER BY day")]
                for table in ("user_daily", "scope_daily", "team_daily")
            ]
        finally:
            store.close()

    runner = CliRunner()
    dates = ["2024-02-28", "2024-02-29", "2024-03-01"]
    result = runner.invoke(
        cli.main, ["collect", "--since", dates[0], "--until", dates[-1], "--with-teams"]
    )
    assert result.exit_code == 0, result.output
    assert [
        line.split()[-1] for line in result.output.splitlines() if line.startswith("Stored")
    ] == dates
    assert "3 days" in result.output
    assert "3 user rows, 300 credits ($3.00), 3 team rollups" in result.output

    separate = collection_env / "separate.db"
    monkeypatch.setenv("COPILOT_DB", str(separate))
    for day in dates:
        single = runner.invoke(cli.main, ["collect", "--day", day, "--with-teams"])
        assert single.exit_code == 0
        assert single.output.endswith(
            f"Stored 1 user rows, 100 credits ($1.00), 1 team rollups for {day}\n"
        )
    assert snapshots(collection_env / "test.db") == snapshots(separate)


def test_collect_same_start_and_end(collection_env):
    args = ["collect", "--since", "2026-10-01", "--until", "2026-10-01"]
    result = CliRunner().invoke(cli.main, args)
    assert result.exit_code == 0, result.output
    assert "Total: Stored 1 user rows, 100 credits ($1.00), 0 team rollups for 1 day" in result.output


def test_collect_days_ends_yesterday(collection_env, monkeypatch):
    monkeypatch.setattr(cli, "yesterday_str", lambda: "2026-01-01")
    result = CliRunner().invoke(cli.main, ["collect", "--days", "2"])
    assert result.exit_code == 0, result.output
    assert result.output.index("2025-12-31") < result.output.index("2026-01-01")
    assert "2 user rows, 200 credits ($2.00), 0 team rollups" in result.output


@pytest.mark.parametrize(
    "options",
    [
        "",
        "--days 0",
        "--days -1",
        "--days 999999999",
        "--day 2026-02-29",
        "--day 20261001",
        "--since 2026-02-01",
        "--until 2026-02-02",
        "--since 2026-02-02 --until 2026-02-01",
        "--since 2026-02-02 --until bad",
        "--day 2026-02-01 --days 1",
        "--day 2026-02-01 --since 2026-02-01 --until 2026-02-02",
        "--days 1 --since 2026-02-01 --until 2026-02-02",
    ],
)
def test_collect_rejects_invalid_dates_before_collection(monkeypatch, options):
    monkeypatch.setattr(
        cli, "run_collection", lambda *a, **kw: pytest.fail("unexpected collection")
    )
    result = CliRunner().invoke(cli.main, ["collect", *options.split()])
    assert result.exit_code == 2
    assert "Error:" in result.output


def test_collect_stops_at_failed_day(collection_env, monkeypatch):
    def fail_second(self, day):
        if day == "2026-01-02":
            raise RuntimeError("offline")
        return []

    monkeypatch.setattr(FakeClient, "users_day", fail_second)
    result = CliRunner().invoke(
        cli.main, ["collect", "--since", "2026-01-01", "--until", "2026-01-03"]
    )
    assert result.exit_code == 1
    assert "Error: " in result.output and "2026-01-02" in result.output.split("Error: ")[1]
    assert "2026-01-03" not in result.output
    store = UsageStore(collection_env / "test.db")
    assert store.monthly_credits("2026-01", scope="acme-corp") == 100
    store.close()
