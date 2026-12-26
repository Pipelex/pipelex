#!/usr/bin/env python3
"""List the docs pages of a scope, and check the claims a script can check.

Two subcommands, both read-only, both run from the repository root:

- ``inventory [SCOPE ...]`` prints one row per page: its group, its length, how
  many commits touched ``pipelex/`` and ``api/`` since the page last changed, and
  the drift contract that already watches it.
- ``candidates [SCOPE ...]`` extracts repository paths, make targets, Pipelex
  commands and their options, configuration keys, Python imports, dotted names,
  class names and environment variables, and prints the ones it cannot find in
  the source.

A SCOPE is a page or a directory under ``docs/``; without one, all of ``docs/``.
Generated pages, and pages that hold nothing but the inclusion of another file, are
left out.

What ``candidates`` prints is a lead, never a finding: a name can be missing
because it is an example, belongs to another project, or is built at run time.
Run it with the repository's own interpreter, ``.venv/bin/python``, because the
command check reads the installed command-line applications.
"""

from __future__ import annotations

import argparse
import fnmatch
import re
import shlex
import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
import tomllib
from dataclasses import dataclass
from importlib import import_module
from pathlib import Path
from typing import Any, get_args, get_origin

from pydantic import BaseModel
from typer.main import get_command

from pipelex.system.configuration.configs import PipelexConfig

# `docs/errors/pipelex/` and `docs/errors/index.md` are written by `make generate-error-registry`.
GENERATED = ("docs/errors/",)
# The published image of the API server, which reads like a path.
DOCKER_IMAGE = "pipelex/pipelex-api"
# Not published pages.
INTERNAL = ("docs/CLAUDE.md",)
FRONT_MATTER = re.compile(r"\A---\n.*?\n---\n", re.DOTALL)
INCLUDE_LINE = re.compile(r'^--8<-- ".*$', re.MULTILINE)

FENCE = re.compile(r"^\s*(?P<ticks>`{3,}|~{3,})(?P<info>.*)$")
INLINE_CODE = re.compile(r"(?<!`)`([^`\n]+)`(?!`)")
REPO_PATH = re.compile(r"^(?:pipelex|api|docs|tests|scripts|\.github|\.claude|\.drift)/[\w./*\-]*$")
DOTTED = re.compile(r"^pipelex(?:_api)?(?:\.\w+)+$")
CLASS_NAME = re.compile(r"^[A-Z][a-z0-9]+(?:[A-Z][A-Za-z0-9]*)+$")
ENV_VAR = re.compile(r"^(?:PIPELEX|MTHDS)_[A-Z0-9_]+$")
CONFIG_KEY = re.compile(r"^(?:runtime|inference|interpreter|run|kit|usage_stats)(?:\.\w+)+$")
PY_IMPORT = re.compile(r"^\s*from (?P<module>pipelex(?:_api)?(?:\.\w+)*) import (?P<names>[^#\n]+)")
MAKE_CALL = re.compile(r"^make\s+(?P<rest>.+)$")
WORD = re.compile(r"\w+")

TOML_TABLE = re.compile(r"^\s*\[(?P<table>[\w.\-]+)\]\s*(?:#.*)?$")
TOML_KEY = re.compile(r"^(?P<key>[\w.\-]+)\s*=")

CONFIG_ROOTS = {"runtime", "inference", "interpreter", "run", "kit", "usage_stats"}
SHELL_LANGS = {"bash", "sh", "shell", "console"}
CLI_APPS = {
    "pipelex": "pipelex.cli._cli",
    "pipelex-agent": "pipelex.cli.agent_cli._agent_cli",
    "pipelex-dev": "pipelex.cli.dev_cli._dev_cli",
}


@dataclass(frozen=True)
class Lead:
    """One claim the script could not find in the source."""

    page: str
    line: int
    kind: str
    claim: str
    note: str


def run_git(*args: str) -> str:
    command = ["git", *args]
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout  # ruff: ignore[subprocess-without-shell-equals-true]


def only_includes(text: str) -> bool:
    body = FRONT_MATTER.sub("", text)
    return bool(INCLUDE_LINE.search(body)) and not INCLUDE_LINE.sub("", body).strip()


def select_pages(scopes: list[str]) -> list[str]:
    tracked = [path for path in run_git("ls-files", "docs").splitlines() if path.endswith(".md")]
    wanted = [scope.rstrip("/") for scope in scopes] or ["docs"]
    for scope in wanted:
        if not any(path == scope or path.startswith(f"{scope}/") for path in tracked):
            sys.exit(f"No tracked docs page under: {scope}")
    pages: list[str] = []
    for path in tracked:
        if path in INTERNAL or path.startswith(GENERATED):
            continue
        if not any(path == scope or path.startswith(f"{scope}/") for scope in wanted):
            continue
        if only_includes(Path(path).read_text(encoding="utf-8")):
            continue
        pages.append(path)
    return pages


# --- inventory ---------------------------------------------------------------


def matches_target(page: str, *, target: str) -> bool:
    if target.endswith("/"):
        return page.startswith(target)
    return page == target or fnmatch.fnmatch(page, target.replace("**/", "*"))


def print_inventory(pages: list[str]) -> None:
    contracts: dict[str, Any] = tomllib.loads(Path("drift.toml").read_text(encoding="utf-8")).get("contracts", {})
    # One walk of the history, newest first: the source commits seen before a page's own latest commit.
    log = run_git("log", "--no-merges", "--format=%x00%cs", "--name-only", "--", "docs", "pipelex", "api")
    churn: dict[str, tuple[int, str]] = {}
    source_commits = 0
    for entry in log.split("\0")[1:]:
        date, *files = entry.split("\n")
        for file in files:
            if file.startswith("docs/") and file not in churn:
                churn[file] = (source_commits, date)
        if any(file.startswith(("pipelex/", "api/")) for file in files):
            source_commits += 1

    print(f"{'WORDS':>6}  {'CHURN':>5}  {'CHANGED':<10}  {'CONTRACT':<24}  PAGE")
    total = 0
    for page in pages:
        words = len(Path(page).read_text(encoding="utf-8").split())
        total += words
        commits, date = churn.get(page, (0, "never"))
        watching = [name for name, body in contracts.items() if any(matches_target(page, target=target) for target in body.get("review", []))]
        print(f"{words:>6}  {commits:>5}  {date:<10}  {', '.join(watching) or '-':<24}  {page}")
    print(f"\n{len(pages)} pages, {total} words")


# --- candidates --------------------------------------------------------------


class Source:
    """What the repository holds, read once."""

    def __init__(self) -> None:
        self.files = run_git("ls-files").splitlines()
        self.dirs = {str(parent) for path in self.files for parent in Path(path).parents}
        self.words: set[str] = set()
        self.text_by_module: dict[str, str] = {}
        for path in self.files:
            # The changelogs and the docs name what is gone, so neither is evidence that a name exists.
            if path.startswith(("docs/", "wip/", ".claude/", ".drift/")) or path.endswith("CHANGELOG.md"):
                continue
            if not path.endswith((".py", ".toml", ".yaml", ".yml", ".json", ".mthds", ".j2", ".html", ".sh")) and not path.endswith("Makefile"):
                continue
            text = Path(path).read_text(encoding="utf-8", errors="replace")
            self.words.update(WORD.findall(text))
            if path.endswith(".py"):
                module = path.removeprefix("api/").removesuffix(".py").removesuffix("/__init__").replace("/", ".")
                self.text_by_module[module] = text
        self.config: dict[str, Any] = tomllib.loads(Path("pipelex/pipelex.toml").read_text(encoding="utf-8"))
        self.make_targets = self._read_make_targets("Makefile")
        self.api_make_targets = {target for path in self.files if path.startswith("api/Makefile") for target in self._read_make_targets(path)}
        self.commands = {name: self._load_command(module) for name, module in CLI_APPS.items()}

    @staticmethod
    def _read_make_targets(path: str) -> set[str]:
        targets: set[str] = set()
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if match := re.match(r"^([\w][\w ./-]*?)\s*:(?!=)", line):
                targets.update(match.group(1).split())
        return targets

    @staticmethod
    def _load_command(module: str) -> Any:
        return get_command(import_module(module).app)

    def has_path(self, path: str) -> bool:
        clean = path.rstrip("/")
        if "*" in clean:
            return any(fnmatch.fnmatch(file, clean.replace("**/", "*")) for file in self.files)
        if clean in self.dirs or clean in self.files or clean == DOCKER_IMAGE:
            return True
        # A gitignored path is made on each machine, so its absence here says nothing.
        command = ["git", "check-ignore", "-q", clean]
        return subprocess.run(command, check=False).returncode == 0  # ruff: ignore[subprocess-without-shell-equals-true]

    def missing_config_part(self, keys: list[str]) -> str | None:
        node: Any = self.config
        for depth, key in enumerate(keys):
            if not isinstance(node, dict):
                return None
            if key not in node:
                # An optional setting has no packaged default, so a field of that name in the source is enough.
                return None if key in self.words else ".".join(keys[: depth + 1])
            node = node[key]
        return None

    @staticmethod
    def unknown_setting(keys: list[str]) -> str | None:
        """Return the part of a TOML example's key that the configuration model does not declare, or None."""
        model: Any = PipelexConfig
        for depth, key in enumerate(keys):
            if key not in model.model_fields:
                return ".".join(keys[: depth + 1])
            annotation = model.model_fields[key].annotation
            candidates = [annotation, *get_args(annotation)]
            nested = [each for each in candidates if isinstance(each, type) and issubclass(each, BaseModel)]
            if get_origin(annotation) in {dict, list} or not nested:
                # A plain value, or a table whose keys the user names: nothing below it can be checked.
                return None
            model = nested[0]
        return None

    def missing_import(self, module: str, *, names: str) -> str | None:
        text = self.text_by_module.get(module)
        if text is None:
            is_package = any(known.startswith(f"{module}.") for known in self.text_by_module)
            return None if is_package else f"no module {module}"
        for name in WORD.findall(re.sub(r"\bas\s+\w+", "", names)):
            if not re.search(rf"\b{name}\b", text) and f"{module}.{name}" not in self.text_by_module:
                return f"{module} does not name {name}"
        return None

    def bad_command(self, line: str) -> str | None:
        try:
            tokens = shlex.split(line, comments=True)
        except ValueError:
            return None
        while tokens and re.match(r"^[A-Z_]+=", tokens[0]):
            tokens.pop(0)
        if tokens[:2] == ["uv", "run"]:
            tokens = tokens[2:]
        # The pages for contributors write `.venv/bin/pipelex-dev`.
        app = Path(tokens[0]).name if tokens else ""
        if app not in self.commands:
            return None
        command = self.commands[app]
        path = [app]
        options = {"--help"}
        flags: list[str] = []
        descending = True
        previous = ""
        for token in tokens[1:]:
            follows_flag, previous = previous.startswith("-"), token
            if token in {"|", "||", "&&", ">", ">>", "<", ";", "\\", "2>", "&"}:
                break
            options.update(opt for param in command.params for opt in (*param.opts, *param.secondary_opts))
            subcommands: dict[str, Any] = getattr(command, "commands", {})
            if token.startswith("--"):
                name = token.split("=", maxsplit=1)[0]
                if re.fullmatch(r"--[a-z][\w-]*", name):
                    flags.append(name)
            elif descending and token in subcommands:
                command = subcommands[token]
                path.append(token)
            elif descending and subcommands and not follows_flag and re.fullmatch(r"[a-z][a-z-]+", token):
                return f"`{' '.join(path)}` has no subcommand {token}"
            else:
                descending = False
        # Prose names a flag beside its group ("`pipelex run --hosted`"), so a subcommand carrying it is enough.
        options |= self._options_below(command)
        for flag in flags:
            if flag not in options:
                return f"`{' '.join(path)}` has no {flag}"
        return None

    def _options_below(self, command: Any) -> set[str]:
        options = {opt for param in command.params for opt in (*param.opts, *param.secondary_opts)}
        for subcommand in getattr(command, "commands", {}).values():
            options |= self._options_below(subcommand)
        return options

    def bad_make_call(self, rest: str) -> str | None:
        targets = self.make_targets
        tokens = rest.split()
        if tokens[:2] == ["-C", "api"]:
            targets, tokens = self.api_make_targets, tokens[2:]
        elif tokens and tokens[0].startswith("-"):
            return None
        for token in tokens:
            if not re.fullmatch(r"[a-z][\w-]*", token):
                return None
            if token not in targets:
                return f"no make target {token}"
        return None


def check_code_span(text: str, *, source: Source) -> tuple[str, str] | None:
    """Return the kind of a claim that does not resolve and why, or None."""
    span = text.strip()
    if any(mark in span for mark in "<>{}…") or "..." in span:
        return None
    if REPO_PATH.match(span):
        return None if source.has_path(span) else ("path", "not in the repository")
    if DOTTED.match(span):
        missing = [part for part in span.split(".") if part not in source.words and part not in source.text_by_module]
        return ("name", f"{missing[0]} is nowhere in the source") if missing else None
    if CONFIG_KEY.match(span):
        missing_part = source.missing_config_part(span.split("."))
        return ("config", f"{missing_part} is not a setting") if missing_part else None
    if ENV_VAR.match(span):
        return None if span in source.words else ("env", "nowhere in the source")
    if CLASS_NAME.match(span):
        return None if span in source.words else ("class", "nowhere in the source")
    if match := MAKE_CALL.match(span):
        note = source.bad_make_call(match.group("rest"))
        return ("make", note) if note else None
    if note := source.bad_command(span):
        return ("command", note)
    return None


def check_fenced_line(line: str, *, lang: str, source: Source) -> tuple[str, str] | None:
    text = line.strip().removeprefix("$ ")
    if lang in SHELL_LANGS:
        if match := MAKE_CALL.match(text):
            note = source.bad_make_call(match.group("rest").split("#")[0])
            return ("make", note) if note else None
        note = source.bad_command(text)
        return ("command", note) if note else None
    if lang in {"python", "py"} and (match := PY_IMPORT.match(line)):
        note = source.missing_import(match.group("module"), names=match.group("names"))
        return ("import", note) if note else None
    return None


def check_toml_line(line: str, *, table: list[str], source: Source) -> tuple[str, str] | None:
    """Check a table header, or a key assigned under ``table``, when the table belongs to the Pipelex configuration."""
    text = line.strip()
    key = TOML_KEY.match(text)
    if not table or table[0] not in CONFIG_ROOTS or not (key or text.startswith("[")):
        return None
    unknown = source.unknown_setting([*table, *key.group("key").split(".")] if key else table)
    return ("config", f"{unknown} is not a setting") if unknown else None


def find_leads(page: str, *, source: Source) -> list[Lead]:
    leads: list[Lead] = []
    text = Path(page).read_text(encoding="utf-8")
    # A class a page names inside one of its own code blocks is that page's example.
    own_names = {word for block in re.findall(r"^\s*```.*?^\s*```", text, re.MULTILINE | re.DOTALL) for word in WORD.findall(block)}
    fence: str | None = None
    lang = ""
    table: list[str] = []
    for number, line in enumerate(text.splitlines(), start=1):
        if match := FENCE.match(line):
            ticks, info = match.group("ticks"), match.group("info").strip()
            if fence is None:
                fence = ticks
                lang = info.split()[0].strip("{.}").lower() if info else ""
                table = []
                continue
            if ticks.startswith(fence) and not info:
                fence = None
                continue
        if fence is not None:
            if lang == "toml":
                if header := TOML_TABLE.match(line):
                    table = header.group("table").split(".")
                elif line.lstrip().startswith("[["):
                    table = []
                problem = check_toml_line(line, table=table, source=source)
            else:
                problem = check_fenced_line(line, lang=lang, source=source)
            if problem:
                leads.append(Lead(page=page, line=number, kind=problem[0], claim=line.strip(), note=problem[1]))
            continue
        for span in INLINE_CODE.findall(line):
            if (problem := check_code_span(span, source=source)) and not (problem[0] == "class" and span in own_names):
                leads.append(Lead(page=page, line=number, kind=problem[0], claim=span, note=problem[1]))
    return leads


def print_candidates(pages: list[str]) -> None:
    source = Source()
    leads = [lead for page in pages for lead in find_leads(page, source=source)]
    for lead in leads:
        print(f"{lead.page}:{lead.line}  [{lead.kind}]  {lead.claim}  ({lead.note})")
    print(f"\n{len(leads)} leads in {len({lead.page for lead in leads})} of {len(pages)} pages")
    print("A page with no lead uses names that exist. Whether its sentences are true is still to be read.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    subparsers = parser.add_subparsers(dest="command", required=True)
    for name in ("inventory", "candidates"):
        subparsers.add_parser(name).add_argument("scope", nargs="*", help="a page or a directory under docs/")
    args = parser.parse_args()
    if not Path("mkdocs.yml").is_file() or not Path("drift.toml").is_file():
        sys.exit("Run this from the root of the pipelex repository.")
    pages = select_pages(args.scope)
    if args.command == "inventory":
        print_inventory(pages)
    else:
        print_candidates(pages)


if __name__ == "__main__":
    main()
