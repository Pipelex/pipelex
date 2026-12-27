---
title: Execution Graph Visualization
description: "Visualize pipeline execution as an interactive graph. Inspect data flow, step order, and intermediate outputs for full auditability of your AI workflows."
---

# Execution Graph Visualization

Full transparency into pipeline execution with interactive visualizations.

## Overview

Every pipeline execution can be visualized as an interactive graph, giving developers full transparency into what happened, in what order, and with what data at each step. By default, a `pipelex run` on your own machine writes the graph outputs (graph spec JSON, Mermaid chart, interactive HTML) to the run's output directory. Pass `--no-graph` to skip them for one run, or set `is_generate_graph = false` under `[interpreter.pipeline_execution]` to turn them off by default. A [run on the hosted API](../tools/cli/run.md#running-on-the-hosted-api) saves the graph spec alone, with the files describing its data, when the API returns one, and draws no chart or page; `--no-graph` skips it there too. To render a saved graph spec and open it in your browser, use `pipelex graph render <graph.json> --open`.

## Interactive HTML Visualization

Inspect any pipeline execution with a local ReactFlow-based interface. Nodes represent pipes and the data between them, edges show data flow, and clicking a node reveals the pipe's settings, or a piece of data's recorded value and its concept's structure. A dry run makes its values up, so its graph shows the structure alone. The visualization supports zooming, panning, and collapsing nested controllers.

The toolbar's style menu switches between the detailed style and the simple one, which tells the method in its own words: what each step does, which stage it belongs to, and the thread its subject follows.

!!! warning "The page contains your method"
    The interactive page holds the source of the method it draws, every `.mthds` file the run reached, prompts and comments included, beside the run's data. Sharing the page shares the method.

## Mermaid Chart Export

Render pipeline diagrams anywhere that supports Mermaid: VS Code, GitHub, web applications, and documentation. Mermaid charts provide a static, embeddable view of the pipeline structure.

## Step-by-Step Data Inspection

Click a data node in the Mermaid viewer, `mermaidflow.html`, to view the actual data at each execution stage:

- **JSON** — Raw structured data
- **Images** — Generated or extracted images
- **Embedded PDFs** — Document content

## CLI Flags

Each flag overrides the configuration for one run. The two data flags apply to runs on your own machine only, and a hosted run refuses them:

- `--graph` / `--no-graph` — Write the execution graph after running a pipeline, or skip it
- `--graph-full-data` / `--graph-no-data` — Include full data payloads in the graph, or generate a structural graph without data

<!-- path verified: resolves to docs/images/flow-chart-example.png -->
![Execution Graph Example](../images/flow-chart-example.png){ width="400" }
