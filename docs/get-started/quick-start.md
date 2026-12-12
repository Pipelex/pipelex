---
title: "Quick Start"
description: "Pipelex lets you build AI methods with your coding agent and run them anywhere: as an MCP for chatbots, as a webapp for people, or via API for your software."
---

<!--
Adapted from the onboarding source's front-door assembly, last re-read against the rendered file at
Pipelex/.github@50ebd3d (onboarding/rendered/front-door.md). Every paragraph and every command is a
block's own words, so a change lands in the blocks first and is then carried here. Step 4 takes the
longer first-run/agent.md rather than the assembly's agent-short.md, plus agent-short.md's sentence
naming Mistral Vibe's skills, and the webapp and API sections
take first-run/webapp.md, key.md, first-run/api-http.md, first-run/api-typescript.md and
first-run/api-python.md, where the assembly only links to them. This page's own are the headings, the
content tabs standing in for the assembly's <details> wrappers, the sentences pointing at other pages (the SDK references are the links-tail blocks), and the closing section, since the assembly's
last block describes the runtime repository that carries it. The Python sample's inputs dict is
wrapped by this repository's ruff format, which formats Python fences in Markdown; the code is the
block's.
-->

# Quick Start

Pipelex lets you build AI methods with your coding agent and run them anywhere: as an MCP for chatbots, as a webapp for people, or via API for your software.

## 1. Sign up

Sign up at [app.pipelex.com](https://app.pipelex.com).

## 2. Save your Pipelex key

Run this once in a terminal, for every agent:

```bash
npx -y @pipelex/code-mcp@latest login
```

It opens [app.pipelex.com](https://app.pipelex.com) in your browser, creates a key for your organization and saves it on your machine, where the Pipelex tools find it in every agent. It needs Node.js 24.14.1 or later on your `PATH`, as the plugin does, so check with `node --version` first. In Windows PowerShell, type `npx.cmd` where this line says `npx`.

## 3. Install the Pipelex Code plugin in your coding agent

The plugin gives your agent the skills that build methods, run them and put them in your software, a hook that checks every edit, and the Pipelex tools.

If you installed the plugin before it was renamed, under the name `pipelex`, replace it once as the [Pipelex Code Plugin](../features/pipelex-plugin.md#install) page says rather than running these commands over it.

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

What the plugin holds, skill by skill, is on the [Pipelex Code Plugin](../features/pipelex-plugin.md) page.

## 4. Ask your agent for the method you want

> Design a method that reads an invoice PDF and returns the supplier, the total and the line items. Then run it on `~/Downloads/invoice.pdf` and save it to my Pipelex account.

`/pipelex-design` writes the method, the hook checks it on every edit, `/pipelex-inputs` gets your file ready, and `/pipelex-run` starts it and prints a run id. Come back to that id for the status, the results or the files it produced, days later if you want. `/pipelex-catalog` saves the method to your account, where your chatbot can run it too. Mistral Vibe names the plugin's skills after it: `/pipelex-code:pipelex-design` and so on.

## Run your methods from your chatbot

The Pipelex MCP is a connector for your chatbot (ChatGPT, Claude): it gives it access to the Pipelex service, so it can list the methods saved in your account and run them right in the conversation. Your methods become your chatbot's tools. To build a method, use the Pipelex Code plugin in a coding agent such as Claude Code, Codex or Mistral Vibe, as in steps 2 to 4 above.

Add the Pipelex MCP in your chatbot's settings by the address below — in Claude, that is **Add custom connector** — then sign in with your Pipelex account when asked. Nothing to install and no key: the Pipelex MCP runs on your signed-in session.

```
https://mcp.pipelex.com/mcp
```

Then ask your chatbot:

> What methods do I have?
>
> Run the invoice method on https://raw.githubusercontent.com/Pipelex/pipelex-cookbook/main/assets/extract_proof_of_purchase/restaurant_invoice.pdf

You get a run id straight away, and you can ask for its status, its results or the files it produced at any time.

Give the file as a URL the Pipelex MCP can reach. In ChatGPT you can attach it to the conversation instead and ask for a run on it; Claude has no way yet to hand the Pipelex MCP a file you attached.

## The other two ways

Your agent builds these too, and each can also be done by hand.

### As a webapp

Ask your agent for a webapp around the method, and `/pipelex-scaffold` creates a new app from the [method-app template](https://github.com/Pipelex/pipelex-sdk/tree/main/method-apps) and leaves it running on your machine. By hand, the same app takes these commands:

```bash
src=$(mktemp -d)
git clone --depth 1 https://github.com/Pipelex/pipelex-sdk.git "$src"
mkdir -p my-app && cp -R "$src/method-apps/webapp-js/." my-app/
cd my-app && git init

export PIPELEX_API_KEY=plx_sk_...
make create METHOD=path/to/my_method.mthds
make dev
```

The app calls Pipelex from its own server code, so it needs a key of its own — create one in your console at [app.pipelex.com](https://app.pipelex.com). `METHOD` is a `.mthds` file, a directory of them, a method id from your catalog (`mt_…`), or a published address. The form and the result view are rendered from the method's own contract, so adding a method writes no form fields.

### Via API

Ask your agent to call the method from your TypeScript or Python code, and `/pipelex-integrate` generates the method's types and one typed call that runs it, through the TypeScript SDK [`@pipelex/sdk`](https://www.npmjs.com/package/@pipelex/sdk) or the Python SDK [`pipelex-sdk`](https://pypi.org/project/pipelex-sdk/). By hand, any software runs a method via API through `POST /v1/start`, with either SDK or with any HTTP client.

Create an API key in your console at [app.pipelex.com](https://app.pipelex.com) and give it to your program as `PIPELEX_API_KEY` — the only thing to configure, since `PIPELEX_BASE_URL` already points at the hosted API.

```bash
export PIPELEX_API_KEY=plx_sk_...
```

=== "HTTP"

    ```bash
    curl -s https://api.pipelex.com/v1/start \
      -H "Authorization: Bearer $PIPELEX_API_KEY" \
      -H "Content-Type: application/json" \
      -d '{
        "method_ref": "github.com/Pipelex/methods/invoice_extraction@v0.1.1",
        "inputs": {"document": {"url": "https://raw.githubusercontent.com/Pipelex/pipelex-cookbook/main/assets/extract_proof_of_purchase/restaurant_invoice.pdf", "mime_type": "application/pdf"}}
      }'
    # 202 → {"pipeline_run_id": "..."}

    RUN_ID=...     # the pipeline_run_id the start returned
    curl -s https://api.pipelex.com/v1/runs/$RUN_ID/results \
      -H "Authorization: Bearer $PIPELEX_API_KEY"
    ```

    The start returns immediately and the run is durable — poll the results route, or fetch them hours later by the same id.

=== "TypeScript"

    ```bash
    npm install @pipelex/sdk
    ```

    ```ts
    import { PipelexApiClient } from "@pipelex/sdk";

    const client = new PipelexApiClient({ apiKey: process.env.PIPELEX_API_KEY });

    const result = await client.startAndWaitForResult({
      method_ref: "github.com/Pipelex/methods/invoice_extraction@v0.1.1",
      inputs: {
        document: { url: "https://raw.githubusercontent.com/Pipelex/pipelex-cookbook/main/assets/extract_proof_of_purchase/restaurant_invoice.pdf", mime_type: "application/pdf" },
      },
    });

    console.log(result.main_stuff);
    ```

    More in the [`@pipelex/sdk` reference](https://github.com/Pipelex/pipelex-sdk/tree/main/js/docs).

=== "Python"

    ```bash
    pip install pipelex-sdk
    ```

    ```python
    import asyncio

    from pipelex_sdk.client import PipelexAPIClient


    async def main() -> None:
        async with PipelexAPIClient() as client:
            result = await client.start_and_wait(
                method_ref="github.com/Pipelex/methods/invoice_extraction@v0.1.1",
                inputs={
                    "document": {
                        "url": "https://raw.githubusercontent.com/Pipelex/pipelex-cookbook/main/assets/extract_proof_of_purchase/restaurant_invoice.pdf",
                        "mime_type": "application/pdf",
                    }
                },
            )
            print(result.main_stuff)


    asyncio.run(main())
    ```

    More in the [`pipelex-sdk` reference](https://github.com/Pipelex/pipelex-sdk/tree/main/python/docs).

**Next:** [what Pipelex is](https://go.pipelex.com/product) · [documentation](https://go.pipelex.com/docs) · [your console](https://app.pipelex.com) · [Discord](https://go.pipelex.com/discord)

## Prefer to run it yourself?

The Pipelex runtime runs your methods from your terminal, either on the hosted Pipelex API once `pipelex login` has saved your key, or on your own machine against the model providers you choose. [Run It Yourself](./run-it-yourself.md) installs it, and [The MTHDS Language Tutorial](./mthds-language-tutorial.md) walks through writing a method by hand.
