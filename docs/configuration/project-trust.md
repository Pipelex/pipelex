---
title: "Project Trust"
description: "Pipelex applies a project's .pipelex/ and .env only once you trust its folder: how to trust one, how to declare trust in CI and on servers, and what to read before using a method you did not write."
---

# Project Trust

A project's configuration decides where your prompts, your files and your keys go: its `.pipelex/` names the inference backends and their addresses, the telemetry destinations and the plugins to load, and its `.env` sets environment variables. A repository you clone can bring both. **Pipelex therefore reads neither until you trust the folder that holds them**, whichever command you run, and also when your own code imports the library.

Your home configuration, in `~/.pipelex/` or the directory `PIPELEX_HOME` names, always applies, its `.env` included.

## Trust a Folder

When Pipelex ignores a project's files, it names them and gives the command that trusts their folder:

```text
Pipelex ignored /home/me/invoices/.pipelex and /home/me/invoices/.env: their folder is not trusted. If you trust what is there, run: pipelex trust /home/me/invoices (…)
```

Look at what the folder holds, then run the command:

```bash
pipelex trust /home/me/invoices
```

It takes one folder or several, and always the folder's own path. Until then, commands run as if the project had no `.pipelex/` and no `.env`: on your home configuration and Pipelex's defaults.

Each interface says it in its own way:

- `pipelex` prints the notice on stderr, before the command's own output.
- `pipelex-agent` adds an `ignored_project_files` member to the problem it reports when a command fails, and otherwise prints one warning on stderr. It has no command that trusts a folder: an agent shows you the command, and the decision is yours.
- The library logs a warning when Pipelex starts.

## What Trust Covers

Trust covers one folder: the `.pipelex/` and the `.env` that stand directly in it, whatever they contain later. It does not cover the folders inside it, so a repository cloned into a trusted project is asked about separately, and so is each worktree of a repository.

- **The `.pipelex/`** is the one of the project around the working directory. It can stand in a parent folder, and that parent is then the folder to trust.
- **The `.env`** is the one of the working directory. When you run a command from a subfolder that has a `.env` of its own, the notice names both folders.

A `.pipelex/` that holds only the `storage/` and `traces/` folders of your own runs carries no configuration, so Pipelex says nothing about it. A `.pipelex/` that is your home configuration directory needs no trust. When it is only a link to that directory, Pipelex reads it, but `pipelex init --local` and `pipelex update --local` write through it only once you trust the project.

## Methods You Did Not Write

Folder trust is about configuration. It does not decide whether a method is safe to use, and Pipelex does not ask you before it loads one. When a method comes from someone else, read these before you use it on your own machine:

- **Its Python files, before you even validate it.** Loading a method imports the Python files that declare its [structure classes](../building-methods/concepts/python-classes.md), and the dry run that validates it imports those holding the functions of its [PipeFunc](../building-methods/pipes/pipe-operators/PipeFunc.md) steps. Importing a file runs its top-level code, with your permissions. So `pipelex validate` and every other command that loads or checks the method can run its Python, for a method fetched by its address as for one in a folder. The functions themselves are called only by a real run.
- **Its inputs file, before you run it.** An `inputs.json` or `inputs.toml` that comes with a method can [name any file you can read](../building-methods/pipes/provide-inputs.md#an-inputs-file-you-did-not-write), and a hosted run uploads the files it names.
- **Its HTML results, before you open or publish them.** They can hold [markup and scripts](../building-methods/concepts/native-concepts.md#html-results-are-untrusted) that came from the method, its inputs or a web page it read.

To check a method without running any of its Python, read its files and do not load it. To validate or run a method you do not trust, do it in a container or a virtual machine that holds nothing you need to protect: its Python still runs there, so give that place no credentials and no network access the method does not need.

## Projects You Create

`pipelex init --local` and `pipelex-agent init` trust the folder in which they create a `.pipelex/`. There are three exceptions:

- When the folder already holds a `.env`, they create the configuration and leave the trust to you, since trusting the folder would apply that `.env` too. They print the command to run.
- When they cannot write in your home configuration directory, such as a read-only one, they create the configuration and say that it does not apply yet.
- When the folder already holds a `.pipelex/` you have not trusted, they stop without changing anything, and so does `pipelex update --local`.

A `.pipelex/` or a `.env` you write by hand needs `pipelex trust`, once.

## CI, Containers and Servers

Where nobody can answer, declare trust with the `PIPELEX_TRUSTED_FOLDERS` environment variable. It takes the absolute path of the folder, or several paths separated by `:` (`;` on Windows), as `PATH` does:

=== "GitHub Actions"

    ```yaml
    env:
      PIPELEX_TRUSTED_FOLDERS: ${{ github.workspace }}
    ```

=== "Dockerfile"

    ```dockerfile
    ENV PIPELEX_TRUSTED_FOLDERS=/app
    ```

=== "Shell"

    ```bash
    export PIPELEX_TRUSTED_FOLDERS="$PWD"
    ```

A leading `~` is expanded. A relative path is ignored, since it would trust whatever folder a command happens to run in, and there is no value that trusts every folder.

!!! warning "Set it in the process environment"
    The variable is read from the environment the process was started with. A `.env` file cannot set it, neither the project's nor the home one: Pipelex discards the line. Your own code must set it before it first imports Pipelex, because the `.env` is read at that import.

The [Pipelex API image](../api-server/configuration.md#pipelex-configuration-files) sets it for its own folder, `/app`. A value you pass to the container replaces the image's.

## Where the Decision Is Kept

`pipelex trust` records the folder in `trusted_folders.toml`, in your home configuration directory, and never in the project:

```toml
# ~/.pipelex/trusted_folders.toml
folders = [
    "/home/me/invoices",
]
```

Paths are absolute, with symbolic links resolved. **To withdraw your trust, delete the line.** A folder you move or rename has to be trusted again at its new path, and a link put in its former place is not trusted.

When the file cannot be read, or is not valid, no folder in it is trusted. The notice then says what is wrong with the file, and Pipelex never overwrites it.

## Usage Statistics

A project can [turn usage statistics off](../setup/usage-statistics.md#turning-them-off) in its `.pipelex/pipelex.toml`. A `.env` can turn them off too. When Pipelex leaves either file unread because the folder is not trusted, it cannot know what it says, so it sends no statistics from there.

## Related Documentation

- [Configuration Overview](index.md) - How the home and project configurations combine
- [`pipelex trust`](../tools/cli/trust.md) - The command's reference
