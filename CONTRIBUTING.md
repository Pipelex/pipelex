# Contributing to Pipelex

Thank you for your interest in contributing! Contributions are very welcome. We appreciate first time contributors and we are happy help you get started. Join our community on Discord and feel free to reach out with questions in the #code-contributions and #pipeline-contributions channels.

Everyone interacting in Discord, codebases, mailing lists, events, or any other Pipelex activities is expected to follow the [Code of Conduct](CODE_OF_CONDUCT.md). Please review it before getting started.

Most of the issues that are open for contributions are tagged with `good first issue` or `help-welcome`. If you see an issue that isn't tagged that you're interested in, post a comment with your approach, and we'll be happy to assign it to you. If you submit a fix that isn't linked to an issue you're assigned, there's chance it won't be accepted. Don't hesitate to ping the Pipelex team on Discord to discuss your choice of issue before getting to work.

We are open to contributions in all areas of our core Pipelex library:

- **Bug fixes**: Crashes, incorrect output, performance issues
- **Feature**: New API, CLI flag, module, test coverage
- **Refactor**: Rethink architecture
- **Chore**: Dependency updates, config tweaks, file renames
- **Docs**: Main docs, SWE Agent rules, tutorials, examples, READMEs
- **CI/CD**: GitHub Actions, packaging, release tooling

## Contribution process

- Fork the Pipelex repository
- Clone the repository locally
- Install dependencies: `make install` (creates .venv and installs dependencies)
- Copy `.env.example` to `.env` and fill in required API keys (at least OpenAI)
- Run checks to make sure all is good: `make check` & `make test`
- Create a branch with the format user_name/category/short_slug where category is one of: `feature`, `fix`, `refactor`, `docs`, `cicd` or `chore`
- Make and commit changes
- Push your local branch to your fork
- Open a PR that [links to an existing Issue](https://docs.github.com/en/issues/tracking-your-work-with-issues/linking-a-pull-request-to-an-issue) which does not include the `needs triage` label
- Write a PR title and description by filling the template
- CI tests will be triggered and maintainers will review the code
- Respond to feedback if required
- Merge the contribution

## Requirements

- Python ≥3.11.5 (the published package supports 3.11.0 and later, but `uv.lock` resolves only from 3.11.5, the first version the patched `soupsieve` supports)
- uv ≥ 0.7.2

## Development Setup

- Fork & clone the repository
- Run `make install` to set up virtualenv and dependencies
- Copy `.env.example` to `.env` and configure API keys
- Use uv for dependency management:
  - Runtime deps: `uv add <package>`
  - Dev deps: `uv add --optional dev <package>`
  - Keep dependencies alphabetically ordered in pyproject.toml

The development interpreter is the one `.python-version` names at the root of the repository, and it serves both the library's `.venv` and the API server's `api/.venv`. The next `make install` moves an environment built on another Python to that version, and so does the next `make -C api install` for the server's. `PYTHON_VERSION=<version> make install` builds the environment on another supported version instead, and the next plain `make install` returns it to the pinned one.

## Pull Request Process

- Fork the Pipelex repository
- Clone the repository locally
- Install dependencies: `make install` (creates .venv and installs dependencies)
- Copy `.env.example` to `.env` and fill in required API keys (at least OpenAI)
- Run checks to make sure all is good: `make check` & `make test`
- Create a branch for your feature/bug-fix with the format user_name/feature/some_feature or user_name/fix/some_bugfix
- Make and commit changes
- Push your local branch to your fork
- When it's ready, re-run quality tests:
- Run `make fix-unused-imports` to removed unused imports
- Run `make check` for formatting & linting with Ruff, and type-checking with Pyright and Mypy
- Run `make test` for test suite
- Open a PR that [links to an existing Issue](https://docs.github.com/en/issues/tracking-your-work-with-issues/linking-a-pull-request-to-an-issue) including a PR title and description
- Mark as Draft until CI passes
- Maintainers will review the code
- Respond to feedback if required
- Merge the contribution

## Environment Setup

- Copy `.env.example` to `.env`
- The `make` targets and the tests apply this checkout's `.env` and `.pipelex/`; to have a `pipelex` command you run yourself apply them, run `.venv/bin/pipelex trust .` once
- Fill in required credentials (OPENAI_API_KEY, AWS_ACCESS_KEY_ID, etc.)
- Never commit `.env`

## SWE Agent Rules

`CLAUDE.md` and `AGENTS.md` are regenerated from `pipelex/kit/agent_rules/` via `make rules`. The committed `CLAUDE.md` is **lean**: it omits the Python and pytest standards, which Pipelex maintainers get from their multi-repo workspace's `.claude/rules/` directory. `AGENTS.md` keeps the full set inline.

If you are contributing without that workspace and want a `CLAUDE.md` that includes the Python and pytest standards inline, run once:

```bash
make rules-claude-standalone
```

That overwrites `CLAUDE.md` with the full standalone version. Do not commit this regenerated file — the lean version is canonical in git.

## License

* **CLA** – The first time you open a PR, the CLA Assistant bot asks you to sign the [Contributor License Agreement](https://github.com/Pipelex/.github/blob/main/CLA.md), one agreement for every Pipelex repository, by posting a comment on the PR. The check reads your signature the next time it runs, so once you have commented, push a new commit or ask a maintainer to re-run it.
* **Code of Conduct** – Be kind. All interactions fall under [`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md).
