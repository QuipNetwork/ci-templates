# AGENTS.md

`ci-templates` holds shared CI templates and `dep-gate`, a CI dependency checker.
`dep-gate` reads lockfiles, queries registries, and applies a policy. It is a CLI.

## Layout

- `src/dep_gate/`: the runtime package.
- `tests/`: pytest tests.
- `.superpowers/`: local plans and reports (ignored by git).

## Commands

- Test: `uv run pytest`
- Lint: `uv run ruff check`
- Type check: `uv run mypy`
- Hooks: `prek install` (runs ruff and mypy before each commit)

## Rules

- The runtime package (`src/dep_gate/`) uses only the Python standard library.
- Dev tools (pytest, ruff, mypy) are dev dependencies only.
- Python 3.11 or newer.
- Ruff and mypy must report zero findings.
