"""An anonymized collection needs a stable salt before contacting GitHub."""

import pytest
from click.testing import CliRunner

from copilot_usage_tracker import cli, sync
from copilot_usage_tracker.policy import load_policy, write_preset
from copilot_usage_tracker.privacy import pseudonym


@pytest.fixture
def anonymize_without_salt(tmp_path, monkeypatch):
    monkeypatch.setenv("COPILOT_POLICY_FILE", str(tmp_path / "missing.yaml"))
    monkeypatch.setenv("COPILOT_ANONYMIZE_USERS", "true")
    monkeypatch.delenv("COPILOT_USER_SALT", raising=False)
    return load_policy()


def test_missing_salt_is_rejected(anonymize_without_salt):
    with pytest.raises(ValueError, match="COPILOT_USER_SALT"):
        anonymize_without_salt.ensure_salt()


def test_initialized_policy_is_stable(tmp_path, monkeypatch):
    monkeypatch.delenv("COPILOT_USER_SALT", raising=False)
    path = write_preset("strict", tmp_path / "policy.yaml")
    first = pseudonym("example", load_policy(path).ensure_salt())
    second = pseudonym("example", load_policy(path).ensure_salt())
    assert first == second


def test_collection_refuses_before_loading_credentials(anonymize_without_salt, monkeypatch):
    monkeypatch.setattr(sync, "load_policy", lambda: anonymize_without_salt)

    def unexpected_settings(*args, **kwargs):
        pytest.fail("must validate anonymization before loading credentials")

    monkeypatch.setattr(sync, "load_settings", unexpected_settings)
    with pytest.raises(ValueError, match="COPILOT_USER_SALT"):
        sync.run_collection("2026-09-08")


def test_export_refuses_before_contacting_github(anonymize_without_salt, monkeypatch):
    monkeypatch.setattr(
        cli, "_policy_and_settings", lambda: (anonymize_without_salt, object(), "acme", None)
    )

    def unexpected_client(*args, **kwargs):
        pytest.fail("must validate anonymization before contacting GitHub")

    monkeypatch.setattr(cli, "BillingReportsClient", unexpected_client)
    result = CliRunner().invoke(cli.main, ["export-tokens", "--year", "2026", "--month", "9"])
    assert result.exit_code == 1
    assert "COPILOT_USER_SALT" in result.output
