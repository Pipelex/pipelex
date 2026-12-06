from enum import StrEnum

from pydantic import BaseModel

from pipelex.system.environment import get_optional_env, is_env_var_truthy

RUN_MODE_ENV_VAR_KEY = "RUN_MODE"
CODEX_CLOUD_ENV_VAR_KEY = "CODEX_CLOUD"
RUN_ENVIRONMENT_ENV_VAR_KEY = "PIPELEX_ENV"


class IntegrationMode(StrEnum):
    CI = "ci"
    CLI = "cli"
    DOCKER = "docker"
    FASTAPI = "fastapi"
    MCP = "mcp"
    N8N = "n8n"
    PYTEST = "pytest"
    PYTHON = "python"

    @property
    def is_pipelex_command_line(self) -> bool:
        """Whether this process serves the `pipelex` or `pipelex-agent` command line, whose user can act on CLI advice.

        Such a user can run `pipelex login` and pass `--hosted`, so an error may offer the hosted Pipelex API as a way out;
        a server, a test run or an embedding program cannot.
        """
        match self:
            case IntegrationMode.CLI:
                return True
            case (
                IntegrationMode.CI
                | IntegrationMode.DOCKER
                | IntegrationMode.FASTAPI
                | IntegrationMode.MCP
                | IntegrationMode.N8N
                | IntegrationMode.PYTEST
                | IntegrationMode.PYTHON
            ):
                return False

    @property
    def runs_methods_for_callers(self) -> bool:
        """Whether this process runs the methods other people send it, as the API server does, rather than its user's own.

        Such a process holds a method package it fetched by address to the rule it holds a request's method to: where
        PipeFunc runs in-process, a fetched package shipping Python is refused rather than imported. A person's own tools,
        the command line, an MCP server they run, an embedding program or a test run, run the packages their user named.
        """
        match self:
            case IntegrationMode.FASTAPI:
                return True
            case (
                IntegrationMode.CI
                | IntegrationMode.CLI
                | IntegrationMode.DOCKER
                | IntegrationMode.MCP
                | IntegrationMode.N8N
                | IntegrationMode.PYTEST
                | IntegrationMode.PYTHON
            ):
                return False


class RunMode(StrEnum):
    NORMAL = "normal"
    UNIT_TEST = "unit_test"
    CI_TEST = "ci_test"
    CODEX_CLOUD = "codex_cloud"
    CODEX_CLOUD_TEST = "codex_cloud_test"

    @classmethod
    def get_from_env_var(cls) -> "RunMode":
        if mode_str := get_optional_env(RUN_MODE_ENV_VAR_KEY):
            return RunMode(mode_str)
        elif is_env_var_truthy(key=CODEX_CLOUD_ENV_VAR_KEY):
            return RunMode.CODEX_CLOUD
        else:
            return RunMode.NORMAL


class WorkerMode(StrEnum):
    """Used for external worker, note that it can be run "for unit tests" even if it's not a unit test."""

    NORMAL = "normal"
    UNIT_TEST = "unit_test"


class RunEnvironment(StrEnum):
    LOCAL = "local"
    DEV = "dev"
    STAGING = "staging"
    PROD = "prod"

    @classmethod
    def get_from_env_var(cls) -> "RunEnvironment":
        return RunEnvironment(get_optional_env(RUN_ENVIRONMENT_ENV_VAR_KEY) or RunEnvironment.DEV)


class ProblemReaction(StrEnum):
    NONE = "none"
    LOG = "log"
    RAISE = "raise"


class ProblemReactions(BaseModel):
    job: ProblemReaction


class RuntimeManager(BaseModel):
    _environment: RunEnvironment = RunEnvironment.get_from_env_var()
    _run_mode: RunMode = RunMode.get_from_env_var()
    _worker_mode: WorkerMode | None = None

    problem_reactions: ProblemReactions = ProblemReactions(
        job=ProblemReaction.LOG,
    )

    def set_run_mode(self, run_mode: RunMode):
        self._run_mode = run_mode

    def set_worker_mode(self, worker_mode: WorkerMode):
        self._worker_mode = worker_mode

    @property
    def environment(self) -> RunEnvironment:
        return self._environment

    @property
    def run_mode(self) -> RunMode:
        return self._run_mode

    @property
    def worker_mode(self) -> WorkerMode | None:
        return self._worker_mode

    @property
    def is_unit_testing(self) -> bool:
        match self.run_mode:
            case RunMode.NORMAL:
                return False
            case RunMode.CODEX_CLOUD:
                return False
            case RunMode.UNIT_TEST:
                return True
            case RunMode.CI_TEST:
                return True
            case RunMode.CODEX_CLOUD_TEST:
                return True

    @property
    def is_ci_testing(self) -> bool:
        match self.run_mode:
            case RunMode.NORMAL:
                return False
            case RunMode.CODEX_CLOUD:
                return False
            case RunMode.UNIT_TEST:
                return False
            case RunMode.CI_TEST:
                return True
            case RunMode.CODEX_CLOUD_TEST:
                return True

    @property
    def is_in_codex_cloud(self) -> bool:
        return self.run_mode in {RunMode.CODEX_CLOUD, RunMode.CODEX_CLOUD_TEST}


runtime_manager = RuntimeManager()
