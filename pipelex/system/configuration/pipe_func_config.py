from pydantic import Field

from pipelex.system.configuration.config_model import ConfigModel


class PipeFuncConfig(ConfigModel):
    # Which PipeFunc execution mode this process runs, selected from the PipeFuncExecutorRegistry the
    # plugins populate (the config-selected-singleton seam, sibling of runtime.storage.method). An open
    # string token: "direct" (core, in-process — imports and runs the customer function here) is the
    # default; "daytona" (our Daytona sandbox plugin) runs it out-of-process. Any non-"direct" mode is a remote/sandbox
    # backend: library loading imports none of the method's Python, scanning its text for structure classes
    # instead, a PipeFunc's validation proves its function's form from its module's text, and the function is
    # imported, checked and run inside the sandbox, which receives the files of its step's tree, never here. This is a hosted-deploy concern, not a
    # client preference, so it is intentionally absent from the .pipelex/ override file.
    #
    # Lives in its own module (not configs.py) so the PipeFuncExecutorRegistry can type its factory
    # against it without importing the heavy configs module, which would close an import cycle through
    # aws_config -> hub. Mirrors how StorageProviderConfig sits in its own module.
    execution_mode: str = Field(strict=False)
    # The most bytes one file a PipeFunc's function returns may hold, and the most all the files one call returns may hold
    # together. The code that stores the files reads them, wherever the function ran: this process for a local run, the
    # host of a sandbox for a sandboxed one (`pipelex.pipe_operators.func.pipe_func_returned_files`).
    max_returned_file_bytes: int = Field(gt=0)
    max_returned_files_bytes: int = Field(gt=0)
