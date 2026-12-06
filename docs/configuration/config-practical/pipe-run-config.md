---
description: "Set execution parameters for pipes, including stack depth limits and runtime behavior for nested pipe calls in your Pipelex project."
---

# Pipe Run Configuration

The `PipeRunConfig` class controls execution parameters for pipes in Pipelex.

## Configuration Options

```python
class PipeRunConfig(ConfigModel):
    pipe_stack_limit: int
    max_pipe_runs: int
```

### Fields

- `pipe_stack_limit`: Maximum depth of nested pipe executions allowed
- `max_pipe_runs`: Maximum number of pipe runs one run starts in all, live or dry

## Example Configuration

```toml
[interpreter.pipe_run]
pipe_stack_limit = 20
max_pipe_runs = 100000
```

## Stack Limit

The `pipe_stack_limit` prevents infinite recursion in pipe execution by:

- Limiting the depth of nested pipe calls
- Throwing an exception when the limit is exceeded
- Protecting against accidental circular dependencies

## Pipe Run Budget

The stack limit bounds how deeply pipe runs nest, not how many a run starts: a controller whose steps or branches each run the level below again multiplies the pipe runs with each level, so a method whose every level runs the level below twice starts a number of them that doubles with each level. Every pipe run, the one the run starts with included, therefore counts against `max_pipe_runs`, and the one that would pass it is refused before it starts with [`pipelex.deployment.pipe_run_budget_exceeded`](../../errors/pipelex/deployment/pipe_run_budget_exceeded.md), a `422` on the API, naming the pipe and the budget.

- The budget covers one run, the concurrent branches of a batch or a parallel included, and a dry run alike; a validation dry-runs each pipe of a bundle as a run of its own, each with a budget of its own.
- The budget travels with the run's parameters, so a worker applies the budget the run was started with. The tally lives in one process, so a distributed run counts each part it runs elsewhere against a budget of its own, such as each workflow a batch dispatches for one of its items: there the bound holds for each such part, not for the run as a whole.
- A request cannot change it.

Every pipe run also hands the event loop back once before it starts, so a run of many pipes that wait on nothing, such as a tree of controllers over templates, lets the other requests a server handles through between two of its pipes.

## Best Practices

- Set a reasonable stack limit based on your pipeline complexity
- Monitor stack usage in complex pipelines

## Related Documentation

- [Executing Pipelines](../../building-methods/pipes/executing-pipelines.md) - How to run pipes and pipelines
- [Pipeline Orchestration](../../features/pipeline-orchestration.md) - Orchestrating complex multi-step pipelines
