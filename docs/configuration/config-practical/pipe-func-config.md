---
description: "Set how PipeFunc steps run and how large the files a PipeFunc function returns may be."
---

# PipeFunc Configuration

The `PipeFuncConfig` class, under `[interpreter.pipe_func]`, controls how the Python functions of [`PipeFunc`](../../building-methods/pipes/pipe-operators/PipeFunc.md) steps run, and the limits on the files they return.

## Configuration Options

```python
class PipeFuncConfig(ConfigModel):
    execution_mode: str
    max_returned_file_bytes: int
    max_returned_files_bytes: int
```

### Fields

- `execution_mode`: where a function runs. `direct`, the default, imports and runs it in this process; a deployment's sandbox plugin registers its own mode, such as `daytona`, which runs it in a sandbox.
- `max_returned_file_bytes`: the most bytes one file a function [returns](../../building-methods/pipes/pipe-operators/PipeFunc.md#returning-a-file) may hold. A larger file fails the step as `pipe.output_invalid`, naming the field of the output that holds it.
- `max_returned_files_bytes`: the most bytes all the files one call of a function returns may hold together.

Both limits are read where the files are stored: by this process for a local run, and by the host of the sandbox when a function runs in one.

## Example Configuration

```toml
[interpreter.pipe_func]
execution_mode = "direct"
max_returned_file_bytes = 52428800    # 50 MiB
max_returned_files_bytes = 104857600  # 100 MiB
```
