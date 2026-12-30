# AGENTS.md

Instructions for AI coding agents, and a quick start for people.

Tracks GitHub Copilot usage and cost for organizations: a command-line tool with a SQLite store and a Streamlit dashboard.

## Set up and check

```bash
pip install -e ".[dev]"
pytest -q
ruff check src tests
```

## Where things are

- `src/copilot_usage_tracker/collector.py`: talks to the GitHub API
- `src/copilot_usage_tracker/billing_reports.py`: billing report exports
- `src/copilot_usage_tracker/store.py`: the SQLite store
- `src/copilot_usage_tracker/tokens.py`: the cost model
- `src/copilot_usage_tracker/insights.py`: summaries and forecasts
- `src/copilot_usage_tracker/privacy.py`: pseudonyms and other privacy features
- `src/copilot_usage_tracker/cli.py`: the commands
- `dashboard/app.py`: the dashboard
- [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md): how it fits together

## Rules for this project

- API changes belong in `collector.py` and `billing_reports.py` only.
- Keep `insights.py` free of network and database calls.
- Never print, log or store a GitHub token. It belongs in the system keyring.
- This tool handles data about real employees. Don't weaken the privacy features, and use made-up names in tests and screenshots.
- Never call the real GitHub API in tests.
- Python 3.10 and newer must work.

## Pull requests

- Fix one issue per pull request, and keep the change small.
- Start with a test that fails, then fix the code. The test should pass afterwards.
- Run every check above and say in the pull request what you ran and what happened. If something fails, say so.
- Link the issue, for example `Fixes #1`, and explain in plain words what was wrong and why the change fixes it.
- Don't reformat code you didn't change, add dependencies without a reason, or weaken a test to make it pass.
- Never commit keys, tokens or personal data. Use made-up values in tests.

Good places to start: [issues labelled `agent-friendly`](https://github.com/Sanjays2402/copilot-usage-tracker/issues?q=is%3Aissue+is%3Aopen+label%3Aagent-friendly). Each one says when the work counts as done.
