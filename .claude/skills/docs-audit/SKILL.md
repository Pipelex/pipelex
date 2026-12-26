---
name: docs-audit
description: >
  Audit the documentation pages under docs/ against the code they describe, and
  report every claim that is no longer true with the evidence for it. Covers one
  page, one section or the whole site, whatever changed recently. Use when the
  user says "audit the docs", "are the docs up to date", "check the docs against
  the code", "review all the docs", "find stale docs", or names a docs page or
  section they suspect has drifted. Reports first and fixes only what the user
  approves. Not for an open drift contract (`make drift-check` failing), which
  is drift-review.
---

# Docs Audit

Read the pages of a scope as a list of claims, hold each claim against the code, and report the ones that are false. `drift-review` asks "this code changed, does the page it is tied to still hold?" and only for the pages `drift.toml` names. This skill asks "is this page true today?" of any page.

**A finding you cannot prove is not a finding.** Each one costs the user a decision, and one wrong finding makes them doubt the rest. Report the evidence with it, or report it as a question.

Work from the root of a checkout that is level with `dev`, since an old checkout yields findings somebody has already fixed: `git fetch origin dev && git merge-base --is-ancestor origin/dev HEAD` succeeds when it is. The audit itself edits nothing.

## 1. Set the scope

```bash
.venv/bin/python .claude/skills/docs-audit/scripts/docs_audit.py inventory [docs/<section> ...]
```

It lists each page with its length, how many commits touched `pipelex/` and `api/` since the page last changed (`CHURN`), and the drift contract that watches it. It leaves out the pages under `docs/errors/`, which are generated from `pipelex/errors/registry/pipelex-error-registry.yaml` and held by `make check-error-registry`, and the pages that hold nothing but the inclusion of another file, such as the changelogs.

- **The user named pages or a section:** that is the scope.
- **The user asked for everything:** the site is far too long for one context. Take it a section at a time, report after each section, and carry on to the next unless the user stops you.
- **The user named nothing:** show them the sections with their sizes and recommend where to start, which is the pages with no contract and high churn, then ask.

Churn decides the reading order and is never evidence. A page untouched for months can be true.

## 2. Run the mechanical pass

```bash
.venv/bin/python .claude/skills/docs-audit/scripts/docs_audit.py candidates [docs/<section> ...]
```

It prints the repository paths, make targets, `pipelex`, `pipelex-agent` and `pipelex-dev` commands and options, configuration keys, imports, dotted names, class names and environment variables that it cannot find in the source.

**These are leads.** Read each one in its sentence before believing it. The usual innocent explanations are:

- a class or path the page invents as an example;
- a name that belongs to another project: the `mthds` CLI, `pipelex-sdk`, a starter repository, the hosted platform, a separate plugin package;
- a page that says the thing is gone, which is true precisely because the script cannot find it;
- a name built at run time.

The script checks that a name exists somewhere, not that the page describes it correctly, so an empty list says nothing about whether the page is true. Pages with no lead at all have turned out to hold a dozen stale claims.

## 3. Read each page against the code

This is where most of the staleness is found. Open the page, and for each claim open the code that decides it.

| The page describes | What decides it |
|---|---|
| A command, an option, its default | the command module under `pipelex/cli/`, and the command's own `--help` |
| A setting, its default, its allowed values | `pipelex/pipelex.toml` for the default; the `ConfigModel` and its validators for the type and the range |
| The MTHDS language: fields, pipe types, rules | the blueprints in `pipelex/pipe_operators/`, `pipelex/pipe_controllers/`, `pipelex/pipe_machinery/`, `pipelex/mthds_parsing/` and `pipelex/core/`, with their validators |
| An API route, its body, its status codes | `api/pipelex_api/routes/`, `api/pipelex_api/schemas/`, and the committed OpenAPI artifact |
| An error code or type | the registry YAML, and the class that raises it |
| Models, presets, vendors we support | `pipelex/kit/configs/inference/`: a vendor is shipped for a capability when a model of that `model_type` is declared for it, not when a driver exists |
| Telemetry and what leaves the machine | `pipelex/system/telemetry/` and `pipelex/kit/configs/telemetry.toml` |
| Storage, file conversion, generated content | `pipelex/tools/` and `pipelex/cogt/content_generation/` |
| Reporting, cost, graphs | `pipelex/reporting/`, `pipelex/graph/` and `pipelex/tracing/` |
| Internals, layering, extension points | the modules themselves: imports, call sites, protocol definitions |
| A contributor convention or gate | the guard's code, the `Makefile` target, the workflow in `.github/workflows/` |
| Another repository | its sibling checkout when there is one; otherwise the claim goes under Questions |

Look in particular for what no script sees:

- **Claims about a set.** *Every*, *only*, *the three*, *the sole exception*, a table that presents itself as complete. These go stale by omission, so searching for the words on the page never reveals it. List the set from the code and compare. The lists that most often fall behind are the pipe types, the native concepts, the subcommands and the supported vendors.
- **Defaults and limits written as values.** Read the number in the source.
- **Behaviour in order or in condition.** "First X, then Y", "falls back to", "raises when", "is ignored if". Follow the code path.
- **Plans that landed or were dropped.** "Not yet", "planned", "for now", "will be".
- **What the page leaves out.** An omission is a finding when the page presents its list as complete, or when the missing thing changes what the reader should do, such as a required field. Otherwise it is a simplification.
- **Two pages that disagree.** At least one of them is wrong, and the code says which.
- **Examples, and what a setting does.** Running it settles more than reading. Work in a directory from `mktemp -d` and `cd` into it, since commands write their results where they stand, and put `PIPELEX_HOME=<that directory>/home DO_NOT_TRACK=1` in front of each command: without it the command reads and completes your own `~/.pipelex`, whose settings can change the result. `pipelex validate bundle <file>`, called by the absolute path of the checkout's `.venv/bin/pipelex`, checks a complete MTHDS bundle with no inference call, and a `.pipelex/pipelex.toml` placed there shows what a setting changes. A fragment is checked against the blueprint. Never start a live run, `pipelex run` without `--dry-run`, to check a page: it spends money.

### Splitting a large scope between agents

One reader holds about 10,000 words of pages, because the code behind them takes far more room than the pages do. Beyond that, hand batches of that size to parallel read-only subagents, a few at a time, keeping pages of one subject together so that one agent reads the matching code once. A reader starts with the longest page and finishes checking one page before opening the next. Each brief carries:

- the absolute path of the checkout and the exact list of pages;
- the mechanical leads for those pages;
- the absolute path of this file, with the instruction to follow sections 3 and 4 and to edit nothing;
- the form to answer in: for each finding the page and line, the sentence quoted, the code that contradicts it as `file:line` with what it says, a proposed correction, and how sure the agent is; then the pages found sound, and any page it did not finish.

**Check every finding an agent returns by opening the cited code yourself** before it goes in the report. Agents report a plausible misreading in the same tone as a fact.

## 4. Try to clear each finding

Before writing a finding down, look for the reading under which the page is right:

- **The noun.** "The operators that call a model" is not refuted by an operator that calls none. Count what the sentence counts.
- **The version.** History stays true: "was introduced in v0.30" is not a claim about today.
- **The audience.** A guide may simplify. It is stale when following it fails or misleads, not when it leaves out a detail.
- **The evidence.** Prove the claim from code, a command's output or the packaged configuration. A docstring, a comment, a test's name or another page can be stale in the same way, so none of them settles it.
- **Which side is wrong.** Some pages are the specification: `docs/migration-ledger.md`, and the convention pages under `docs/contribute/`. When one of those disagrees with the code, the bug may be in the code. Report the disagreement and let the user say which side moves.

## 5. Report

```markdown
## Docs audit: <scope>

### Stale (would mislead a reader)
**`docs/<page>.md:<line>`: <what is wrong, in one line>**
> <the sentence on the page>
- Evidence: `<file:line>` or `<command>` → <what it says>
- Fix: <the corrected text, or what to remove>

### Minor
Imprecise rather than misleading, one line each, with the evidence.

### Code or docs?
Disagreements where the page may be the one that is right.

### Questions
Claims the code cannot settle: intent, roadmap, another service's behaviour.

### Checked and sound
The pages read in full with nothing to report.

### Not covered
Pages in the scope that were not read, and why.

### Seen outside the scope
Stale claims on other pages, and bugs in the code, met on the way.
```

Put first what makes a reader fail: a command that errors, a setting that is refused, an import that does not exist. Then wrong behaviour and defaults, then wrong internal names. Say plainly which pages were only passed through the script and never read. An audit that finds nothing is a result, reported with what was checked.

## 6. Fix what the user approves

- **Correct the fact and keep the reasoning around it.** The explanation of why something is so is the part of a page nobody can regenerate.
- **Prefer a correction that cannot go stale again:** name the class instead of a count, link to the reference page instead of copying a default, say what a rule is instead of listing today's cases.
- Describe the present as if it had always been so. What changed belongs in the changelog.
- A generated page is fixed in its source, and an included page in the file it includes.
- Read `docs/CLAUDE.md` before moving, renaming or deleting a page, because its redirects live in two places.
- Run `make docs-check`, which builds the site strictly and catches broken links, then `make agent-check`.

A finding whose fix belongs in the code is reported, not slipped into a docs change.

## 7. Propose a contract where staleness will recur

When a page was stale because a few identifiable source files moved without it, propose a contract for `drift.toml` in the report: its triggers, its review target, and the finding that justifies it. If the comparison is mechanical, propose a derived check instead. **Never add a contract without the user's explicit yes**; `docs/contribute/drift-contracts.md` says why the manifest stays small.
