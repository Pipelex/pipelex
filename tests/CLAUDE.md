# Targeted Test Guide

In this public repository an agent never runs the full suite (`make agent-test`) locally: it runs only the tests relevant to what it changed, through `test-gate` when the workspace's gate asks for it, runs `make agent-check` before every push, and lets the CI on the draft pull request run the everyday selection, which is every test but the slow ones and those listed under "Tests no pull request into `dev` runs" below. The draft's green CI is the validation for landing, and the pull request into `main` runs the full matrix, slow tests included.

## Command template

```bash
.venv/bin/pytest -n auto -m "<USUAL_PYTEST_MARKERS>" -o log_level=WARNING --tb=short -q <paths>
```

Replace `<USUAL_PYTEST_MARKERS>` with the expression of that name in the `Makefile`, copied from there so it cannot drift: it is the selection `make agent-test` runs, before that target also drops the slow tests. A targeted run passes no `--slow-test-seconds`, so it keeps the slow tests, which is right for the few tests that cover your change.

Replace `<paths>` with the test directories from the mapping below. Concatenate paths when multiple source areas are touched.

## Tests no pull request into `dev` runs

The CI on a pull request into `dev` runs `GHA_PYTEST_MARKERS` (in the `Makefile`) with the slow tests dropped, so two classes of tests escape it. When you change the code they cover, run their files yourself as a focused local run:

- **The slow tests**, those whose recorded duration in `.test_durations` reaches `SLOW_TEST_SECONDS` (`docs/contribute/test-duration-map.md`). Only the full matrix on pull requests into `main` (`tests-full-check.yml`) runs them, so a regression only they catch would otherwise surface at the release. A targeted run passes no `--slow-test-seconds`, so the command template above keeps them.
- **The tests marked `gha_disabled`**: the provider tests (`tests/integration/pipelex/providers/`) and the AWS tests (`tests/integration/pipelex/tools/aws/`), which need credentials, and end-to-end CLI tests (`tests/e2e/pipelex/cli/`, `tests/e2e/agent_cli/`) that are slow subprocess runs or need a working `.pipelex` config. The root `Makefile`'s `GHA_MARKER_SELECTION` excludes them, and so does the server's `gha-tests` in `api/Makefiles/Makefile_basics.mk`, which writes the expression inline, so no CI job runs them; the one exception is `TestFundamentals`, the boot check `tests-check.yml` runs explicitly. The command template above keeps them; list them with `grep -rl "mark.gha_disabled" tests api/tests`.

The tests marked `pipelex_api` (a live hosted API, `docs/contribute/hosted-end-to-end-tests.md`), `document_conversion` (soffice or Gotenberg) and live inference run in no CI job either; each has its own target and its own guide.

## Source-to-test mapping

| Changed source | Test paths to run |
|---|---|
| `pipelex/cli/` | `tests/unit/pipelex/cli/ tests/integration/pipelex/cli/ tests/e2e/pipelex/cli/ tests/e2e/agent_cli/` |
| `pipelex/codegen/` | `tests/unit/pipelex/codegen/ tests/integration/pipelex/codegen/` |
| `pipelex/cogt/` | `tests/unit/pipelex/cogt/ tests/integration/pipelex/cogt/` |
| `pipelex/core/` | `tests/unit/pipelex/core/ tests/integration/pipelex/core/ tests/integration/pipelex/pipes/` |
| `pipelex/graph/` | `tests/unit/pipelex/graph/ tests/e2e/pipelex/graph/` |
| `pipelex/kernel/` | `tests/unit/pipelex/kernel/ tests/unit/pipelex/pipe_operators/ tests/integration/pipelex/pipes/` |
| `pipelex/kit/` | `tests/unit/pipelex/kit/ tests/integration/pipelex/kit/` |
| `pipelex/language/` | `tests/unit/pipelex/language/ tests/integration/pipelex/language/` |
| `pipelex/libraries/` | `tests/unit/pipelex/libraries/ tests/integration/pipelex/libraries/` |
| `pipelex/mthds_parsing/` | `tests/unit/pipelex/mthds_parsing/ tests/integration/pipelex/language/` |
| `pipelex/pipe_controllers/` | `tests/unit/pipelex/pipe_controllers/ tests/integration/pipelex/pipes/` |
| `pipelex/pipe_machinery/` | `tests/unit/pipelex/pipe_machinery/ tests/integration/pipelex/pipe_machinery/` |
| `pipelex/pipe_operators/` | `tests/unit/pipelex/pipe_operators/ tests/integration/pipelex/pipes/` |
| `pipelex/pipe_run/` | `tests/unit/pipelex/pipe_run/ tests/integration/pipelex/pipes/` |
| `pipelex/pipe_signature/` | `tests/unit/pipelex/pipe_signature/ tests/integration/pipelex/pipe_signature/` |
| `pipelex/pipeline/` | `tests/unit/pipelex/pipeline/ tests/integration/pipelex/pipeline/` |
| `pipelex/plugins/` | `tests/unit/pipelex/plugins/ tests/integration/pipelex/plugins/` |
| `pipelex/providers/` | `tests/unit/pipelex/providers/ tests/integration/pipelex/providers/` |
| `pipelex/system/` | `tests/unit/pipelex/system/ tests/integration/pipelex/system/` |
| `pipelex/tools/` | `tests/unit/pipelex/tools/ tests/integration/pipelex/tools/` |

Note: `pipe_controllers/`, `pipe_operators/`, and `pipe_run/` share integration tests at `tests/integration/pipelex/pipes/` -- deduplicate the path when multiple of these areas are touched.

## Cross-cutting triggers

Add these to any targeted run when applicable:

- **Config TOML changes** (`pipelex/pipelex.toml`, `pipelex/kit/configs/`): also run `make tb` (boot test)
- **`.mthds` file changes**: also add `tests/integration/pipelex/pipes/`
- **Test fixtures changed** (`tests/data/`, `tests/cases/`): also run tests that import from those fixtures

## Broad changes rely on the draft's CI

Some changes reach further than any targeted run can follow:

- Changes span 3+ source areas from the mapping above
- Changes touch `pyproject.toml`, `tests/conftest.py`, or `tests/helpers/`
- Changes touch root-level modules: `pipelex/__init__.py`, `pipelex/runtime_hub.py`, `pipelex/interpreter_hub.py`
- Changes touch `pipelex/system/configuration/` (config loading affects everything)
- Refactors touching base exceptions or shared base classes

For these, run the targeted tests of the areas you touched, slow and `gha_disabled` ones included, then push and open the pull request as a draft: its CI runs the everyday selection across the whole tree, and its green run is what validates the change for `dev`. The slow tests outside the areas you touched run only on the pull request into `main`, so a release (`/release`) is gated by that pull request's full matrix, never by a local full run.

## Quick reference

| Command | When to use |
|---|---|
| `make tb` | Config/TOML-only changes (boot sanity check) |
| `make agent-check` | Always run after code changes (linting, formatting, type checking) |
| `.venv/bin/pytest … <paths>` | The targeted run above, slow tests included; also how you run `gha_disabled` test files |
| The draft pull request's CI | The everyday selection, for every change; never `make agent-test` locally in this public repository |
