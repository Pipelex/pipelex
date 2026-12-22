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
    max_loop_turns: int
```

### Fields

- `pipe_stack_limit`: Maximum depth of nested pipe executions allowed
- `max_pipe_runs`: Maximum number of pipe runs one run starts in all, live or dry
- `max_loop_turns`: Maximum number of turns one run takes round one loop of its method

## Example Configuration

```toml
[interpreter.pipe_run]
pipe_stack_limit = 50
max_pipe_runs = 100000
max_loop_turns = 10
```

## Stack Limit

The `pipe_stack_limit` prevents infinite recursion in pipe execution by:

- Limiting the depth of nested pipe calls, at 50 by default, a loop's turns included
- Throwing an exception when the limit is exceeded, with `pipe.stack_overflow`
- Protecting against recursion that nests too deeply, whatever the loop turn limit below allows

## Loop Turn Limit

A method may loop: a `PipeCondition` whose outcome runs a pipe already running above it, such as the sequence the condition is a step of, starts one more turn of that loop, provided the condition has an outcome that leaves it (see [Loops](../../building-methods/pipes/pipe-controllers/PipeCondition.md#loops)). A pipe started while it is already on the run's pipe stack is a turn of the loop it closes, its turn being the number of times it is already on the stack. The pipe is told by its domain and code together, so a pipe that runs another domain's pipe of the same code closes no loop. The turn past `max_loop_turns` is refused before the pipe starts, with [`pipelex.deployment.loop_turn_limit_exceeded`](../../errors/pipelex/deployment/loop_turn_limit_exceeded.md), a `422` on the API, naming the loop in order (`draft_loop -> review_draft -> draft_loop`) and the turn it would have started, so a condition that never chooses its way out stops with an error that says so rather than a generic stack overflow.

- The limit is the runtime's, never written in a method. The configuration gives the deployment's default, and a host may state its own for each run, which then replaces it: `max_loop_turns` on `PipeRunParamsFactory.make_run_params`, on `PipelexMTHDSProtocol`, on `pipeline_run_setup`, on a `PipeRunOrder`, and on the API's `/execute` and `/start` requests, where a multi-tenant host sends the limit of the caller's plan.
- The limit travels with the run's parameters, so a worker applies the limit the run was started with.
- A loop's turns are pipe runs nested in one another, so the stack limit still bounds them, and `max_pipe_runs` stays the final budget of the run.
- A dry run follows a loop once, so a validation never goes round one: see [Loops](../../building-methods/pipes/pipe-controllers/PipeCondition.md#loops).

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
