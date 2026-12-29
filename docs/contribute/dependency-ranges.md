---
title: "Dependency Ranges"
description: "How this repository chooses the version ranges of its dependencies: when to cap one and when to adapt the code, what each cap waits for, how to raise one, and what to do when the dependency canary is red."
---

# Dependency ranges

`pip install pipelex` does not read this repository's `uv.lock`. It takes the newest release of every dependency that `pyproject.toml` allows, so a range is a promise that every version inside it works, the ones published after us included. The committed lock hides a broken promise from us: our tests, and pull request CI, run on the locked versions, while a user's fresh install runs on others.

The **dependency canary**, `.github/workflows/dependency-canary.yml`, checks that promise every day. This page says how a range is chosen, what the present caps wait for, and what to do when the canary fails.

## Cap or adapt

When a new release of a dependency breaks something, there are two answers.

- **Adapt the code** when the fix is small and a test proves it, on both the locked version and the latest one the range allows. The range does not change, unless supporting both shapes would cost more than it is worth: the floor then moves up to the first release with the new shape.
- **Cap the range** when production code breaks and the fix is a piece of work of its own, or when we cannot tell whether it breaks. The cap goes just under the first release that is broken or not assessed, and the comment above the line in `pyproject.toml` says what fails and what lifting the cap takes.

A cap has a cost: an application that needs the newer release cannot install Pipelex beside it. A refused install is still better than one that fails at the first call, or that returns a wrong value without a word. So cap when in doubt, and give each cap a work item that lifts it, because nothing else will.

Do not cap a dependency only because it might break one day. The canary says when it does.

## What each cap waits for

| Dependency | Range | Why it is capped | What lifting it takes |
|---|---|---|---|
| `anthropic` | under 1.0 | From 2.0 `messages.create` and `messages.stream` take no `temperature`, which the Claude worker always passes, so every call fails. 1.0 already breaks the worker's tests. | Moving the worker to the 2026-10-21 Messages API |
| `openai` | under 3.0 | Version 3 has not been assessed against the OpenAI workers. | Live text, structured, image and Responses calls on version 3 |
| `posthog` | under 8.0 | The test proving that customers' source lines are stripped from an error report can no longer observe what version 8 sends. | That proof, on version 8 |
| `pydantic` | under 2.14 | The JSON schema of a `Decimal` became that of "a number or a text", so a class rebuilt from its schema loses the field's type and limits. | Carrying the type in the schema some other way |
| `typer` | one minor version | Pipelex subclasses `TyperGroup` and overrides `main` and `make_context`, so it depends on what typer keeps inside, which a minor release may change. | The canary's `Beyond typer cap` job green on the next minor version |
| `huggingface_hub` | under 2.6 | 2.6 drops inference providers that a Hugging Face model may name. | Dropping those providers, or reaching them another way |
| `instructor` | under 2.0 | A planned major version we have not assessed. | Assessing it once it is published |

The comment above a capped line in `pyproject.toml` says the same, and names the work item that lifts the cap when there is one.

The `pydantic` cap is the one to lift first, since so many packages share that dependency.

The other upper bounds in `pyproject.toml` stop at a version we have not assessed either. An exact pin, such as `mthds`, is a different thing: that package and ours are released to move together.

### typer and click

Since 0.26, typer carries its own private copy of click, so a class of the `click` package never matches an object typer built. Pipelex goes through typer's public names, `typer.core.TyperGroup`, `TyperCommand`, `TyperOption` and `TyperArgument`, `typer.Abort` and `typer.Exit`, and never imports `click`, which it does not declare as a dependency, nor `typer._click`. Ruff refuses both imports, in the tests as well.

An error a command raises for the user to read derives from `PipelexCLIError`. `PipelexRootGroup`, from which the root of every CLI derives, prints its message in a panel on stderr and exits with code 1.

## Raising a cap

1. Read the dependency's changelog between the two versions, and the comment above the range.
2. Try the new version without touching the lock, in a throwaway environment: a copy of the repository, or `uv pip install --upgrade <package>` in an environment you will recreate. `uv pip install` ignores the ranges.
3. Run the tests of what uses it, then prove what the tests cannot. For a provider SDK that is one live call of each kind the worker makes, since our tests replace the SDK's client or its answers.
4. Fix the code, then raise the bound in `pyproject.toml`, correct or remove its comment, and correct the table above.
5. Move that package alone in the lock, with `uv lock --upgrade-package <package>`, and check in the diff which others moved with it.
6. Dispatch the canary on the branch and read it.

Raising a floor is the same work, plus a changelog entry: an application holding an older version must upgrade it.

## When the canary is red

A scheduled run that fails posts to `#alerting-github`, with the failed jobs and a link to the run. It has three jobs.

**`Latest deps within ranges`** resolves every dependency to the newest version our ranges allow, then runs the suite and a few real commands. When it is red, a fresh install is probably broken today, so treat it as a defect users already have:

1. Find the package. Compare the versions in the step `Upgrade dependencies to latest within ranges` with those of the last green run, or upgrade the suspects one by one in a throwaway environment.
2. Reproduce the failure on that package alone, everything else on the locked versions.
3. Decide between capping and adapting, as above. When the repair will take more than a day, cap first: a cap can be released at once.
4. Release. Versions already published keep their ranges, so only a new release repairs a fresh install.

A test that fails on the locked versions as well has nothing to do with a dependency. The canary runs the suite in one piece while pull request CI splits it, so it is often a test that leaves something behind for the ones after it. It also runs the slow tests, which pull request CI into `dev` leaves out ([The Test Duration Map](test-duration-map.md)), so it can be the first to run one that a merged change broke.

**`Beyond typer cap`** installs the newest typer, cap or not, and runs the tests of what we build on typer's classes. When it is red nobody is affected yet, since the cap holds: it says what to fix before raising the bound. The scheduled run posts it all the same.

**`API server, latest deps within ranges`** does the same for the server in `api/`: it runs the server's own tests on the newest versions, then installs the `pipelex` and `pipelex-api` wheels into a bare environment and imports the server. When it alone is red, look first at what only the server uses. A repair ships with a release of `pipelex`, since both are published together.

### Running it by hand

```bash
gh workflow run dependency-canary.yml --ref <branch>
```

runs the canary on a branch and posts nothing. Ticking the input `notify` posts the outcome whatever it is, which tests the notification: `-f notify=true`, from `dev` or `main` only, the two branches the `slack-notify` Environment admits.
