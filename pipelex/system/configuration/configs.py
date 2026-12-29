from enum import StrEnum
from typing import Annotated, Literal, Self

from pydantic import Field, field_validator, model_validator

from pipelex.cogt.config_cogt import InferenceConfig
from pipelex.cogt.doc_gen.doc_gen_limits_config import DocGenLimitsConfig
from pipelex.core.pipes.declared_count_bounds import DECLARED_ITEM_COUNT_CEILING
from pipelex.graph.graph_config import GraphConfig
from pipelex.hosted.run_config import RunConfig
from pipelex.language.mthds_config import MthdsConfig
from pipelex.methods.methods_config import MethodsConfig
from pipelex.system.configuration.config_model import ConfigModel
from pipelex.system.configuration.config_root import ConfigRoot
from pipelex.system.configuration.pipe_func_config import PipeFuncConfig
from pipelex.system.error_tracking.error_tracking_config import ErrorTrackingConfig
from pipelex.tools.audio_conversion.audio_conversion_config import AudioConversionConfig
from pipelex.tools.aws.aws_config import AwsConfig
from pipelex.tools.document_conversion.document_conversion_config import DocumentConversionConfig
from pipelex.tools.log.log_config import LogConfig
from pipelex.tools.markdown.markdown_conversion_config import MarkdownConversionConfig
from pipelex.tools.network.network_config import NetworkConfig
from pipelex.tools.pdf.pdf_reading_config import PdfReadingConfig
from pipelex.tools.secrets.secrets_config import SecretsProviderConfig
from pipelex.tools.storage.storage_config import StorageConfig
from pipelex.tools.tabular.table_reading_config import TableReadingConfig


class ConfigPaths:
    # Dev-only config (not synced with kit)
    DEV_CONFIG_DIR_PATH = "./.pipelex-dev"


class ValidationErrorReaction(StrEnum):
    RAISE = "raise"
    LOG = "log"
    IGNORE = "ignore"


class AgentTarget(StrEnum):
    CURSOR = "cursor"
    AGENTS = "agents"
    CLAUDE = "claude"


class KitConfig(ConfigModel):
    preferred_agent_targets: list[AgentTarget] = Field(strict=False)

    @field_validator("preferred_agent_targets", mode="before")
    @classmethod
    def _coerce_targets(cls, value: object) -> object:
        if isinstance(value, list):
            return [AgentTarget(item) if isinstance(item, str) else item for item in value]  # pyright: ignore[reportUnknownVariableType]
        return value

    @model_validator(mode="after")
    def _validate_targets(self) -> Self:
        if not self.preferred_agent_targets:
            msg = "preferred_agent_targets must contain at least one target"
            raise ValueError(msg)
        if AgentTarget.CURSOR in self.preferred_agent_targets and len(self.preferred_agent_targets) > 1:
            msg = "preferred_agent_targets cannot mix 'cursor' with other targets (cursor uses a separate mechanism)"
            raise ValueError(msg)
        return self


class PipeRunConfig(ConfigModel):
    """`[interpreter.pipe_run]`: the bounds of one run's pipe runs.

    `pipe_stack_limit` bounds how deeply pipe runs nest. `max_pipe_runs` bounds how many one run starts in all, live or
    dry: a controller whose steps or branches each run the level below again multiplies them with each level, which a
    bound on depth leaves open (`pipelex.pipe_run.pipe_run_budget`). `max_loop_turns` bounds how many times a run goes round
    one loop: a pipe started while it is already on the run's pipe stack is one more turn of the loop it closes.
    """

    pipe_stack_limit: int
    max_pipe_runs: int = Field(ge=1)
    max_loop_turns: int = Field(ge=1)


class ReportingConfig(ConfigModel):
    is_log_costs_to_console: bool
    is_generate_cost_report_file_enabled: bool
    cost_report_dir_path: str
    cost_report_base_name: str
    cost_report_extension: str
    cost_report_unit_scale: Annotated[float, Field(gt=0)]


class TracingBackend(StrEnum):
    NDJSON = "ndjson"
    DYNAMODB = "dynamodb"


class NdjsonTracingConfig(ConfigModel):
    traces_dir: str


class DynamoDBTracingConfig(ConfigModel):
    table_name: str
    region: str
    # How long a trace event is kept: each item is written with a `ttl` this many days past its write, the attribute
    # the events table expires items on.
    retention_days: Annotated[int, Field(ge=1)]


class TracingConfig(ConfigModel):
    is_enabled: bool
    backend: TracingBackend = Field(strict=False)
    ndjson: NdjsonTracingConfig | None = None
    dynamodb: DynamoDBTracingConfig | None = None


class ObserverConfig(ConfigModel):
    observer_dir: str


class ScanConfig(ConfigModel):
    # Lax so the TOML array converts to a set; a string or a number is still refused.
    excluded_dirs: frozenset[str] = Field(strict=False)


class MethodTreeLimitsConfig(ConfigModel):
    """`[interpreter.method_tree_limits]`: the limits this machine lists a method tree under before reading any file.

    A limit left unset is not checked. They are this machine's own policy, not the hosted plane's: the lister counts
    files and sums their sizes while it walks, and refuses a tree past one of them before hashing anything, so a
    directory handed over by mistake is refused in moments rather than read in full. `max_match_steps` bounds the work
    of its exclusion patterns, those of its `.gitignore` files and of its manifest's `exclude`, which the other limits
    do not see. It is counted in steps, never by the clock, so a tree takes the same number on every machine.
    """

    max_files: int | None = Field(default=None, ge=1)
    max_total_bytes: int | None = Field(default=None, ge=0)
    max_file_bytes: int | None = Field(default=None, ge=0)
    max_match_steps: int | None = Field(default=None, ge=1)


class MethodLimitsConfig(ConfigModel):
    """`[interpreter.method_limits]`: what this runtime accepts of a method it loads for a validation or a run.

    `max_declared_item_count` is the most items a method may declare for one slot: an input or an output written
    `Concept[N]`, or a controller step's `nb_output = N`, and the most a run may ask for with `output_multiplicity`. A
    dry run builds one mock item per declared item, so the limit bounds what a few lines of a method can make a
    validation build. It is a runtime limit, not a rule of the language: a request may carry its own maximum, which a
    hosted plane derives from the caller's plan, and which only ever raises this one, the larger of the two being in
    force (`pipelex.core.pipes.declared_item_count`).

    `max_declared_item_count_ceiling` is the most a request's own maximum may state. A request's maximum comes from
    public JSON, so without a ceiling any caller could raise its own limit; a deployment behind a trusted front that
    sets the maximum from the caller's plan, such as the hosted plane, raises the ceiling to the highest plan's maximum.
    The deployment's own `max_declared_item_count` may not pass it either. Neither can pass `DECLARED_ITEM_COUNT_CEILING`,
    the most digits the parser reads in a count.

    `max_dry_run_mock_items` is the most mock items one in-process validation or dry run builds in all, whatever the
    slots: the per-slot maximum leaves their sum and their products unbounded, such as many inputs each declaring the
    maximum, or a batch over a list whose every branch builds another list. A distributed dry run counts each of its
    worker activities against a budget of its own. A request cannot change it. A mock object counts as many items as it
    holds objects, itself and every object nested in it at any depth, and an object with many fields as several.

    `max_dry_run_mock_text_characters` is the most characters of mock text one in-process validation or dry run builds
    in all, such as the texts a dry run fills to a field's `min_length`, which the mock-item budget counts once whatever
    their length. The steps its draws of texts from a `pattern` take are held to the same number, on a count of their
    own. A distributed dry run counts each of its worker activities against a budget of its own. A request cannot change
    it.

    `max_method_load_pattern_search_seconds` is the most time the searches of authored `pattern` facts in the examples
    and defaults of one method load may take together, each search still stopped at its own time limit: a load past it
    refuses the pattern it was searching as malformed. The dry runs of one in-process validation have a budget of the
    same time for the values they mock and make of them, and a validation past it is refused. A request cannot change it.

    `max_run_input_pattern_search_seconds` is the most time the searches of authored `pattern` facts in one run's input
    values may take in each of the two steps that check them, each search still stopped at its own time limit and the
    values of one input at their shared limit: the shaping of its structured inputs' fields has this budget, and the
    check of every slot's values at its entry pipe's input gate has it again. A value searched past it is refused as not
    checked. A request cannot change it.

    `max_expected_shape_fields` is how many fields an example of a concept's shape renders before it stops expanding
    nested concepts: the example a refused input's message quotes, an inputs template and an output's JSON or Python
    rendering (`StuffSpec.render_stuff_spec`); a class it expands is written whole. Past it, a nested concept is named
    rather than expanded (`ConceptRepresentationGenerator`), so a concept whose fields each hold the next concept cannot
    make any of them render an example that multiplies at every level.

    `max_file_input_walk_visits` is the most pipes run setup visits when it walks the entry pipe to find the steps that
    will read a run's file inputs (`pipelex.pipeline.file_input_consumers`), a pipe reached with the same tracked inputs
    being visited once, and a thousand of the steps and tracked inputs the visits go through counting as one more visit. A
    method whose walk would visit more is refused as the method's own: by its validation, whose dry run on mock inputs
    walks as a run with files would, and by a run's setup before any of its inputs is stored.

    `max_needed_inputs_walk_steps` is the most steps the walks finding what a method's pipes need may take in all, one for
    each pipe they look at and one for each input or stored name they carry from it. All the walks made in one state of the
    libraries share the count (`pipelex.pipe_controllers.controller_walk_memo`), so a method's validation has one budget
    however many pipes it holds. A method past it is refused as the method's own when it is validated, and so is a run whose
    libraries were loaded without a validation. A request cannot change it.

    `max_shape_description_nodes` is the most nodes one description of shapes describes, counting a concept or a class at
    every place it is held: the input and output form descriptors of a method's pipes (`pipelex.pipeline.input_form`),
    each derived once for all of them, and the shape of one input of a PipeDocGen step
    (`pipelex.cogt.doc_gen.input_shape`). Past it, every further concept or class reached is described as unknown, so a
    concept whose fields each hold several fields of the next one cannot make a description multiply at every level.
    Nothing is refused.

    `max_nested_image_paths` is the most image fields one structure a template reads may hold at any depth, counting each
    place a nested structure is held: a structure whose every level holds the level below more than once holds a number
    of them that doubles with each level, and a pipe whose template reads one holding more is refused when it is built
    (`pipelex.core.stuffs.image_field_search`). A request cannot change it.
    `max_repeated_values` and `max_repeated_characters` bound how much writing a value out may repeat of the parts it
    shares, beyond the distinct parts it holds: a `PipeCompose` field written `{ from = "x" }` holds the very value `x`
    names, so a chain of steps each copying the last value into two fields doubles what is written at every step while
    the run holds almost nothing. A pipe's output, and the run's values together when they are written out, are refused
    past either limit (`pipelex.core.stuffs.repeated_values`). A value that shares nothing is never refused.

    `max_validation_dry_run_seconds` is the most time the dry runs of one in-process validation may take together, its
    sweep of every pipe and the dry run that draws its graph, the method's loads not counted: past it they are stopped and the validation is refused
    (`pipelex.pipeline.validation_deadline`). A dry run calls no model, so an ordinary method validates well within it. A
    run has no such deadline. A request cannot change it.
    """

    max_declared_item_count: int = Field(ge=1, le=DECLARED_ITEM_COUNT_CEILING)
    max_declared_item_count_ceiling: int = Field(ge=1, le=DECLARED_ITEM_COUNT_CEILING)
    max_dry_run_mock_items: int = Field(ge=1)
    max_nested_image_paths: int = Field(ge=1)
    max_dry_run_mock_text_characters: int = Field(ge=1)
    max_method_load_pattern_search_seconds: float = Field(gt=0)
    max_run_input_pattern_search_seconds: float = Field(gt=0)
    max_expected_shape_fields: int = Field(ge=1)
    max_file_input_walk_visits: int = Field(ge=1)
    max_needed_inputs_walk_steps: int = Field(ge=1)
    max_shape_description_nodes: int = Field(ge=1)
    max_repeated_values: int = Field(ge=0)
    max_repeated_characters: int = Field(ge=0)
    max_validation_dry_run_seconds: float = Field(gt=0)

    @model_validator(mode="after")
    def validate_max_declared_item_count_within_ceiling(self) -> Self:
        """Refuse a deployment maximum past the deployment's own ceiling, which every maximum in force stays under."""
        if self.max_declared_item_count > self.max_declared_item_count_ceiling:
            msg = (
                f"max_declared_item_count ({self.max_declared_item_count}) passes max_declared_item_count_ceiling "
                f"({self.max_declared_item_count_ceiling}) under [interpreter.method_limits]: raise the ceiling with it."
            )
            raise ValueError(msg)
        return self


class CrateClassCacheConfig(ConfigModel):
    """`[interpreter.crate_class_cache]`: the concepts and structure classes this process keeps per crate it loaded.

    `max_classes` bounds the classes kept over all crates, one of many fields counting as several, the least recently used
    crate leaving first; zero keeps none, so every load of a crate builds its classes again. See `pipelex/libraries/crate_class_cache.py`.
    """

    max_classes: int = Field(ge=0)


class BuilderConfig(ConfigModel):
    fix_loop_max_attempts: int
    default_output_dir: str
    default_bundle_file_name: str
    default_directory_base_name: str


class PipelineExecutionConfig(ConfigModel):
    is_normalize_data_urls_to_storage: bool
    is_mock_inputs: bool
    is_generate_graph: bool
    is_generate_usage: bool
    graph: GraphConfig

    # Bounded fan-out concurrency for PipeBatch (the in-process backpressure pillar, short of a durable execution backend).
    # An integer caps the number of branches executed at once; the literal "unbounded" disables the bound.
    max_concurrency: Annotated[int, Field(ge=1)] | Literal["unbounded"]

    def with_execution_overrides(
        self,
        *,
        generate_graph: bool | None = None,
        generate_usage: bool | None = None,
        force_include_full_data: bool | None = None,
        mock_inputs: bool | None = None,
    ) -> Self:
        """Create a copy of this config with optional overrides.

        Args:
            generate_graph: If not None, overrides is_generate_graph (graph node/edge events + GraphSpec assembly).
            generate_usage: If not None, overrides is_generate_usage (emit usage/cost tracing events).
            force_include_full_data: If not None, overrides all graph.data_inclusion flags
                (stuff_json_content, error_stack_traces).
            mock_inputs: If not None, overrides is_mock_inputs. When True, generates mock
                data for missing required inputs (for dry-run validation).

        Returns:
            A new PipelineExecutionConfig with the specified overrides applied.
        """
        updates: dict[str, bool | GraphConfig] = {}

        if generate_graph is not None:
            updates["is_generate_graph"] = generate_graph

        if generate_usage is not None:
            updates["is_generate_usage"] = generate_usage

        if mock_inputs is not None:
            updates["is_mock_inputs"] = mock_inputs

        if force_include_full_data is not None:
            new_data_inclusion = self.graph.data_inclusion.model_copy(
                update={
                    "stuff_json_content": force_include_full_data,
                    "error_stack_traces": force_include_full_data,
                }
            )
            updates["graph"] = self.graph.model_copy(update={"data_inclusion": new_data_inclusion})

        if updates:
            return self.model_copy(update=updates)
        return self


class PluginsConfig(ConfigModel):
    # Names of discovered plugins to skip at startup (a denylist; discovery is the
    # source of truth for presence). Denylisting a plugin core requires
    # unconditionally is a startup error. There is intentionally no allowlist.
    disabled: list[str]


class RuntimeConfig(ConfigModel):
    """Kernel-layer, process-scoped infrastructure — what ``runtime_hub`` brokers.

    The machinery present at execution time whatever is loaded, per
    ``docs/contribute/hub-layering.md``: storage, secrets, logging, cloud credentials,
    error tracking, reporting, tracing, observation, outbound network posture, document and audio conversion, spreadsheet and PDF reading limits,
    the limits a document is laid out and printed under, the Markdown converted to HTML at once,
    and the plugin system's own denylist.
    """

    storage: StorageConfig
    network: NetworkConfig
    secrets: SecretsProviderConfig
    document_conversion: DocumentConversionConfig
    audio_conversion: AudioConversionConfig
    table_reading: TableReadingConfig
    pdf_reading: PdfReadingConfig
    doc_gen_limits: DocGenLimitsConfig
    markdown_conversion: MarkdownConversionConfig
    log: LogConfig
    error_tracking: ErrorTrackingConfig
    aws: AwsConfig
    reporting: ReportingConfig
    tracing: TracingConfig
    observer: ObserverConfig
    plugins: PluginsConfig


class InterpreterConfig(ConfigModel):
    """Library-scoped method machinery — what ``interpreter_hub`` brokers.

    Everything that only means something once ``.mthds`` content is loaded: parsing,
    pipe execution parameters, pipeline orchestration, source discovery and authoring.
    """

    mthds: MthdsConfig
    methods: MethodsConfig
    pipe_run: PipeRunConfig
    pipe_func: PipeFuncConfig
    pipeline_execution: PipelineExecutionConfig
    scan: ScanConfig
    method_tree_limits: MethodTreeLimitsConfig
    method_limits: MethodLimitsConfig
    crate_class_cache: CrateClassCacheConfig
    builder: BuilderConfig


class UsageStatsConfig(ConfigModel):
    """`[usage_stats]`: whether pipelex may send its anonymous usage statistics.

    The switch is read from two files alone, never from this merged model: pipelex's packaged configuration, where a
    packager may ship `false`, and the project's own `.pipelex/pipelex.toml`, where a team commits `false`; both can only
    turn statistics off (`pipelex.system.usage_stats.usage_stats_switches`). The model declares the table so that a file
    carrying it loads, and validates it like every other setting.
    """

    enabled: bool


class PipelexConfig(ConfigRoot):
    runtime: RuntimeConfig
    inference: InferenceConfig
    interpreter: InterpreterConfig
    run: RunConfig
    kit: KitConfig
    usage_stats: UsageStatsConfig
