---
title: "Pipelex Code Plugin"
description: "The Pipelex Code plugin for Claude Code, Codex and Mistral Vibe: skills that build and run methods, a hook that checks every edit, and the Pipelex tools."
---

<!--
The install commands and the sentences around them are adapted from the onboarding source's
front-door assembly, last re-read against the rendered file at Pipelex/.github@50ebd3d
(onboarding/rendered/front-door.md): the blocks login.md, install/claude-code.md, install/codex.md and
install/mistral-vibe.md, copied verbatim, the Node.js requirement included, and agent-short.md's
sentence naming Mistral Vibe's skills. The skills, the hook and the tools summarize the plugin's own README, which stays their
reference.
-->

# Pipelex Code Plugin

The Pipelex Code plugin is how you build methods with your coding agent, Claude Code, Codex or Mistral Vibe: it gives your agent the skills that write and run them, a hook that checks every edit, and the Pipelex tools. It works against the hosted Pipelex API, so you need an account at [app.pipelex.com](https://app.pipelex.com) and the Pipelex key you save once with the login below.

Its source, its full documentation and its release notes are at [github.com/Pipelex/pipelex-plugins](https://github.com/Pipelex/pipelex-plugins).

## Install

First save your Pipelex key. Run this once in a terminal, for every agent:

```bash
npx -y @pipelex/code-mcp@latest login
```

It opens [app.pipelex.com](https://app.pipelex.com) in your browser, creates a key for your organization and saves it on your machine, where the Pipelex tools find it in every agent. It needs Node.js 24.14.1 or later on your `PATH`, as the plugin does, so check with `node --version` first. In Windows PowerShell, type `npx.cmd` where this line says `npx`.

The plugin was called `pipelex` before `pipelex-plugins` v0.29.0, and no update reaches a copy installed under that name. If you installed it then, replace it once, as the plugin's install guide says for [Claude Code](https://github.com/Pipelex/pipelex-plugins/blob/main/docs/install.md#updating-in-claude-code), [Codex](https://github.com/Pipelex/pipelex-plugins/blob/main/docs/install.md#updating-in-codex) and [Mistral Vibe](https://github.com/Pipelex/pipelex-plugins/blob/main/docs/install.md#coming-from-an-earlier-setup), instead of running the commands below over it.

=== "Claude Code"

    ```bash
    claude plugin marketplace add Pipelex/pipelex-plugins
    claude plugin install pipelex-code@pipelex-plugins
    ```

    The plugin loads in your next Claude Code session; in a session already open, run `/reload-plugins`. The skills, the hook that checks every edit and the Pipelex tools load with it. The Pipelex tools use the key the login saved. To have the hook validate your methods too, run `/plugin configure pipelex-code@pipelex-plugins` in a session and paste a key (create one in your console at [app.pipelex.com](https://app.pipelex.com)): Claude Code stores it in your system keychain and hands it to the hook and to the Pipelex tools, in place of the login's key. Requires Claude Code 2.1.139 or later. The plugin's hook and the Pipelex tools run on Node.js, so you need Node.js 24.14.1 or later on your `PATH`.

    Claude Code also loads what you have added to your Claude account, so if you added the Pipelex MCP to Claude, Claude Code has it too. An agent with the plugin does not need the Pipelex MCP, and there is nothing to turn off: when both are present, the Pipelex MCP defers to the plugin's tools.

=== "Codex"

    ```bash
    codex plugin marketplace add Pipelex/pipelex-plugins
    codex plugin add pipelex-code@pipelex-plugins
    ```

    Then start Codex. Its first session with the plugin opens a **Hooks need review** screen, because Codex runs no hook until you trust it: choose **Review hooks** to read the Pipelex hook and trust it, or **Trust all and continue**. The Pipelex tools use the key the login saved. To have the hook validate your methods too, export a key in your shell profile, `export PIPELEX_API_KEY=plx_sk_...` (create one in your console at [app.pipelex.com](https://app.pipelex.com)): Codex hands it to the hook and to the Pipelex tools, in place of the login's key. Requires Codex 0.141 or later, on macOS or Linux. The plugin's hook and the Pipelex tools run on Node.js, so you need Node.js 24.14.1 or later on your `PATH`.

=== "Mistral Vibe"

    If you set `PIPELEX_HOME`, add `--env PIPELEX_HOME=<folder>` to the `vibe mcp add` line before you run it: Vibe hands the Pipelex tools none of your shell's variables, and a second `vibe mcp add pipelex-code` is refused.

    ```bash
    # Get the plugin and link it into Vibe's plugins folder
    git clone https://github.com/Pipelex/pipelex-plugins.git ~/.local/share/pipelex-plugins
    mkdir -p "${VIBE_HOME:-$HOME/.vibe}/plugins"
    ln -s ~/.local/share/pipelex-plugins/pipelex-code-vibe "${VIBE_HOME:-$HOME/.vibe}/plugins/pipelex-code"

    # Add the Pipelex tools to Vibe
    vibe mcp add pipelex-code --transport stdio --command npx --arg=-y --arg @pipelex/code-mcp@latest --startup-timeout-sec 60
    ```

    Then start a new Vibe session, where `/plugins` lists the plugin. Vibe has no plugin marketplace, so it loads the plugin from your copy of its repository, and the Pipelex tools go in your Vibe configuration, which starts them in your project. The tools use the key the login saved; to have the hook validate your methods too, export the key in the shell you start Vibe from, `export PIPELEX_API_KEY=plx_sk_...` (create one in your console at [app.pipelex.com](https://app.pipelex.com)). Requires Mistral Vibe 3.0.4 or later, on macOS or Linux. The plugin's hook and the Pipelex tools run on Node.js, so you need Node.js 24.14.1 or later on your `PATH`.

Then ask your agent for the method you want, as in step 4 of the [Quick Start](../get-started/quick-start.md#4-ask-your-agent-for-the-method-you-want).

## Skills

Your agent picks the skill your request calls for, and you can also name one yourself. Mistral Vibe names the plugin's skills after it: `/pipelex-code:pipelex-design` and so on.

| Skill | What it does |
|-------|--------------|
| `/pipelex-design` | Designs a method contract-first and writes it as `.mthds` files |
| `/pipelex-edit` | Makes an edit that keeps a method's contract, and proves it with a validation before and after |
| `/pipelex-meaning` | Writes a method's meaning once it validates, so its form and its results read well |
| `/pipelex-organize` | Regroups a method's files into a layout you can browse, without changing what the method does |
| `/pipelex-explain` | Explains a method in plain language — its contract, its flow and every pipe — and writes nothing |
| `/pipelex-inputs` | Prepares a method's inputs from your files, from synthetic data or from a template |
| `/pipelex-synthetic-inputs` | Makes the test files a method needs when you have none |
| `/pipelex-run` | Runs a method on the hosted Pipelex API and follows the run to its status, its results and its files |
| `/pipelex-catalog` | Saves a method to your Pipelex account, lists what is saved there, and pulls a saved method back to disk |
| `/pipelex-lab` | Frames a use case into candidate methods, then runs, scores and fixes them round after round within a budget you agree |
| `/pipelex-integrate` | Wires a method into your TypeScript or Python code, with generated types and one typed call through an SDK |
| `/pipelex-scaffold` | Starts a new project around a method, such as a web app from the method-app template |

[Each skill in detail, and what it needs](https://github.com/Pipelex/pipelex-plugins/blob/main/docs/skills.md).

## The hook

After every edit to a `.mthds` file, the hook lints it and formats it in place on your machine, offline, then validates the whole method on the hosted Pipelex API when you have given your agent a key (the key the login saved does not reach the hook). A failed check returns to your agent with the line to fix. Without one, the hook still lints and formats every edit and skips only the validation. [How the hook works](https://github.com/Pipelex/pipelex-plugins/blob/main/docs/hooks.md).

## The Pipelex tools

The tools the skills call to validate a method, prepare its inputs, run it, generate typed code and reach your saved methods start with your agent, on Node.js. [The tools, one by one](https://github.com/Pipelex/pipelex-plugins/blob/main/docs/skills.md#the-pipelex-tools).

## Related Documentation

- [Quick Start](../get-started/quick-start.md) — sign up, install the plugin and run your first method, then run it from your chatbot, as a webapp or via API
- [MTHDS Language](mthds-language.md) — the language the plugin's skills write
- [Run It Yourself](../get-started/run-it-yourself.md) — the Pipelex runtime in your terminal, running methods on the hosted Pipelex API or on your own machine
