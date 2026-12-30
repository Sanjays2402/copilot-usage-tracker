"""Command-line interface."""

from __future__ import annotations

import json
import os
import shutil

import click

from .audit import AuditLogger
from .auth import (
    TokenNotFoundError,
    delete_from_keyring,
    mask_token,
    prompt_token,
    resolve_token,
    save_to_keyring,
    validate_token,
)
from .billing_reports import BillingReportsClient
from .budgets import Budget, check_budgets
from .collector import BillingClient
from .config import load_settings
from .policy import (
    PRESET_DESCRIPTIONS,
    default_policy_path,
    load_policy,
    write_preset,
)
from .privacy import pseudonym
from .store import UsageStore
from .sync import run_collection, summary_line, wire_client
from .tokens import PriceBook


def _api_base(policy) -> str:
    return policy.network.api_base or os.environ.get("COPILOT_API_BASE", "https://api.github.com")


def _policy_and_settings(require_token: bool = True):
    """Load policy.yaml (if present), then settings honoring it."""
    policy = load_policy()
    settings = load_settings(policy, require_token=require_token)
    scope = settings.enterprise or settings.org
    if require_token and not policy.scope_allowed(scope):
        raise click.ClickException(
            f"Scope {scope!r} is not in policy.yaml allowed_scopes; "
            "collection refused by enterprise policy."
        )
    audit = AuditLogger(policy.audit.path, policy.audit.enabled)
    return policy, settings, scope, audit


@click.group()
@click.version_option()
def main() -> None:
    """Track GitHub Copilot AI-credit usage and dollar costs at enterprise scale."""


@main.command("init-policy")
@click.option(
    "--preset",
    type=click.Choice(sorted(PRESET_DESCRIPTIONS)),
    default="standard",
    help="; ".join(f"{k}: {v}" for k, v in PRESET_DESCRIPTIONS.items()),
)
@click.option(
    "--output",
    default=None,
    help="Where to write policy.yaml (default: the configured policy path)",
)
def init_policy(preset: str, output: str | None) -> None:
    """Write a starter enterprise policy file (adapts the tool to company rules)."""
    # Resolved here (not as an import-time default) so COPILOT_POLICY_FILE
    # set after import is honored and importing the CLI has no side effects.
    path = write_preset(preset, output or default_policy_path())
    click.echo(f"Wrote {path} (preset: {preset})")
    click.echo("Review it, set allowed_scopes if needed, then re-run your commands.")


@main.command()
@click.option(
    "--days",
    type=int,
    default=None,
    help="Purge rows older than N days (default: policy retention_days)",
)
@click.option(
    "--dry-run",
    is_flag=True,
    default=False,
    help="Report how many rows would be purged without deleting anything",
)
def purge(days: int | None, dry_run: bool) -> None:
    """Delete stored rows older than the retention window."""
    policy = load_policy()
    days = days if days is not None else policy.privacy.retention_days
    if not days or days <= 0:
        raise click.ClickException(
            "No retention window configured: pass --days or set "
            "privacy.retention_days in policy.yaml"
        )
    settings = load_settings(policy, require_token=False)
    store = UsageStore(settings.db_path)
    if dry_run:
        counts = store.count_older_than(days)
        store.close()
        total = sum(counts.values())
        click.echo(f"Would purge {total} rows older than {days} days: {counts}")
        return
    counts = store.purge_older_than(days)
    store.close()
    total = sum(counts.values())
    click.echo(f"Purged {total} rows older than {days} days: {counts}")


@main.command()
@click.option("--day", required=True, help="Report day as YYYY-MM-DD")
@click.option("--with-teams", is_flag=True, help="Also fetch user-teams and build team rollups")
def collect(day: str, with_teams: bool) -> None:
    """Pull a day's usage reports from GitHub and store local snapshots."""
    try:
        summary = run_collection(day, with_teams=with_teams, progress=click.echo)
    except (TokenNotFoundError, ValueError) as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(summary_line(summary))


@main.command("export-tokens")
@click.option("--year", type=int, required=True)
@click.option("--month", type=int, required=True)
@click.option(
    "--report-type",
    type=click.Choice(["ai_usage", "summarized", "detailed"]),
    default="ai_usage",
    help="Billing report type to request",
)
def export_tokens(year: int, month: int, report_type: str) -> None:
    """Pull the AI usage report export (per-model input/output tokens + $).

    Uses the billing reports export API -- the only server-side source of
    per-user/day/model token counts. Verify the request payload against
    GitHub's current billing-reports docs if the API rejects it.
    """
    policy, settings, scope, audit = _policy_and_settings()
    anonymize = policy.privacy.anonymize_users
    try:
        salt = policy.ensure_salt() if anonymize else ""
    except ValueError as exc:
        raise click.ClickException(str(exc)) from exc
    client = wire_client(BillingReportsClient(settings, audit=audit), policy)
    store = UsageStore(settings.db_path)

    payload = {"type": report_type, "year": year, "month": month}
    click.echo(f"Requesting {report_type} report for {year}-{month:02d} ...")
    report_id = client.create_report(payload)
    url = client.wait_for_report(report_id)
    rows = client.download_csv(url)
    click.echo(f"Downloaded {len(rows)} rows")

    stored = 0
    for r in rows:
        user = str(r.get("user") or r.get("user_login") or "")
        if anonymize and user:
            user = pseudonym(user, salt)
        store.upsert_model_day(
            str(r.get("day") or r.get("date") or f"{year}-{month:02d}-01"),
            scope,
            str(r.get("model") or r.get("sku") or "unknown"),
            user_login=user,
            input_tokens=r.get("input", 0),
            output_tokens=r.get("output", 0),
            cache_read_tokens=r.get("cache_read", 0),
            cache_write_tokens=r.get("cache_write", 0),
            gross_amount_usd=r.get("gross_amount", 0),
            net_amount_usd=r.get("net_amount", 0),
        )
        stored += 1
    totals = store.model_token_totals(f"{year}-{month:02d}", scope)
    click.echo(
        f"Stored {stored} model rows: "
        f"{totals['input_tokens']:,} input / {totals['output_tokens']:,} output tokens"
    )
    store.close()


@main.command()
@click.option("--month", required=True, help="Billing month as YYYY-MM")
@click.option("--scope", default=None, help="Limit to one scope")
@click.option("--plan", type=click.Choice(["business", "enterprise"]), default="business")
@click.option("--seats", type=int, default=0, help="Granted seats for cost math")
@click.option(
    "--overage/--no-overage", default=False, help="Bill credits beyond the pooled allowance"
)
def report(month: str, scope: str | None, plan: str, seats: int, overage: bool) -> None:
    """Print the dollar-cost report for a month."""
    policy = load_policy()
    settings = load_settings(policy, require_token=False)
    store = UsageStore(settings.db_path)
    credits = store.monthly_credits(month, scope)
    book = PriceBook.for_plan(plan, overage_allowed=overage)
    result = book.monthly_cost(seats, credits)
    result["month"] = month
    result["scope"] = scope
    result["top_users"] = store.top_users(month)
    click.echo(json.dumps(result, indent=2))
    store.close()


@main.command()
@click.option("--year", type=int, required=True)
@click.option("--month", type=int, required=True)
@click.option("--user", default=None, help="Single user login (enterprise billing API)")
def billing(year: int, month: int, user: str | None) -> None:
    """Dump exact AI-credit billing items from GitHub's billing API."""
    policy, settings, _scope, audit = _policy_and_settings()
    client = wire_client(BillingClient(settings, audit=audit), policy)
    items = client.ai_credit_usage(year, month, user=user)
    # Truncate the *list*, never the JSON text: slicing the serialized text
    # produced invalid JSON that broke scripts parsing this command's output.
    shown = items[:100]
    click.echo(json.dumps(shown, indent=2))
    if len(items) > len(shown):
        click.echo(
            f"… showing {len(shown)} of {len(items)} items (pass --user to narrow it down)",
            err=True,
        )


@main.command()
@click.option("--limit", type=float, required=True, help="Budget limit in USD")
@click.option("--spent", type=float, required=True, help="Spend so far in USD")
@click.option("--scope", default="enterprise")
def budget_check(limit: float, spent: float, scope: str) -> None:
    """Evaluate a budget and print any alerts."""
    alerts = check_budgets([Budget(scope=scope, limit_usd=limit, spent_usd=spent)])
    if not alerts:
        click.echo("OK: within budget")
    for a in alerts:
        click.echo(a.message)


@main.command()
@click.option("--credits", type=float, required=True, help="AI credits consumed")
@click.option("--seats", type=int, default=0)
@click.option("--plan", type=click.Choice(["business", "enterprise"]), default="business")
@click.option("--overage/--no-overage", default=False)
def estimate(credits: float, seats: int, plan: str, overage: bool) -> None:
    """Estimate a month's dollar cost from credit usage and a price book."""
    book = PriceBook.for_plan(plan, overage_allowed=overage)
    click.echo(json.dumps(book.monthly_cost(seats, credits), indent=2))


@main.command()
def login() -> None:
    """Guided GitHub authentication. The token is never stored by this tool."""
    try:
        token, source = resolve_token()
        click.echo(f"Already authenticated via {source} (token {mask_token(token)}).")
        click.echo("Run `copilot-usage logout` to remove a keyring token and switch methods.")
        return
    except TokenNotFoundError:
        pass
    if shutil.which("gh"):
        click.echo(
            "Tip: `gh auth login` once and this tool will reuse that session with no new secret."
        )
    token = prompt_token()
    if not token:
        raise click.ClickException("No token entered.")
    policy = load_policy()
    try:
        login_name, scopes = validate_token(token, _api_base(policy))
    except Exception as exc:
        raise click.ClickException(f"Token validation failed: {exc}") from exc
    click.echo(f"Token is valid for @{login_name}" + (f" (scopes: {scopes})" if scopes else ""))
    if click.confirm(
        "Save it to your OS keyring so future runs don't ask again?",
        default=True,
    ):
        try:
            save_to_keyring(token)
        except Exception as exc:
            raise click.ClickException(
                f"Could not access the OS keyring ({exc}). "
                "Use GITHUB_TOKEN in your environment instead."
            ) from exc
        click.echo("Saved to OS keyring. `copilot-usage logout` removes it.")
    else:
        click.echo("Not saved. Set GITHUB_TOKEN in your environment to use it non-interactively.")


@main.command()
def logout() -> None:
    """Remove the GitHub token from the OS keyring."""
    if delete_from_keyring():
        click.echo("Removed the token from the OS keyring.")
    else:
        click.echo("No token stored in the OS keyring.")
    click.echo("Note: GITHUB_TOKEN and `gh` CLI sessions are managed outside this tool.")


@main.command()
def auth() -> None:
    """Show how the GitHub token is sourced, and validate it."""
    try:
        token, source = resolve_token()
    except TokenNotFoundError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"source: {source}")
    click.echo(f"token:  {mask_token(token)}")
    try:
        login_name, scopes = validate_token(token, _api_base(load_policy()))
        click.echo(f"valid:  yes, @{login_name}" + (f" (scopes: {scopes})" if scopes else ""))
    except Exception as exc:
        raise click.ClickException(f"Token validation failed: {exc}") from exc


@main.command()
def tray() -> None:
    """Launch the desktop system-tray app (popup dashboard on click)."""
    try:
        from tray.app import main as tray_main
    except ImportError as exc:
        raise click.ClickException(
            f'Desktop dependencies missing ({exc}). Install them with: pip install -e ".[desktop]"'
        ) from exc
    tray_main()


if __name__ == "__main__":
    main()
