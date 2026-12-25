from pipelex import log
from pipelex.cogt.doc_gen.doc_gen_limits_config import DocGenLimitsConfig
from pipelex.core.stuffs.repeated_values import REPEATED_VALUES_FALLBACK, RepeatedValuesLimits
from pipelex.plugins.pipe_func_executor_registry import DIRECT_PIPE_FUNC_EXECUTION_MODE
from pipelex.runtime_hub import get_optional_config, get_optional_integration_mode, get_required_config
from pipelex.system.configuration.configs import PipelexConfig
from pipelex.system.environment import get_optional_env
from pipelex.tools.log.log_fields import USER_ACTION_FIELD
from pipelex.tools.markdown.markdown_conversion_config import MARKDOWN_CONVERSION_FALLBACK, MarkdownConversionConfig
from pipelex.tools.pdf.pdf_reading_config import PdfReadingConfig
from pipelex.tools.tabular.table_reading_config import TableReadingConfig

METHODS_FETCH_ON_MISS_ENV_VAR = "PIPELEX_METHODS_FETCH_ON_MISS"

_ENV_TRUTHY = {"1", "true", "yes", "on"}
_ENV_FALSY = {"0", "false", "no", "off"}


def get_config() -> PipelexConfig:
    singleton_config = get_required_config()
    if not isinstance(singleton_config, PipelexConfig):
        msg = f"Expected {PipelexConfig}, but got {type(singleton_config)}"
        raise TypeError(msg)
    return singleton_config


def get_pipe_func_execution_mode() -> str:
    """The selected PipeFunc execution mode in this process (non-raising; defaults to ``direct``).

    Read from the optional config (``interpreter.pipe_func.execution_mode``) so it is safe to call
    from pydantic validators that may run before the global config is set (e.g. very early boot or
    isolated unit tests). When no config is set, or it is not a PipelexConfig, the answer is
    ``direct`` — the in-process mode, which keeps the default path byte-identical to the pre-seam
    behavior. Selecting a sandbox backend is a deployment CONFIG concern (the hosted runner and the
    worker set it in their ``.pipelex`` overrides), not an env var.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return DIRECT_PIPE_FUNC_EXECUTION_MODE
    return optional_config.interpreter.pipe_func.execution_mode


def is_method_fetch_on_miss_enabled() -> bool:
    """Whether a missed address-based method reference may be fetched from the network (non-raising).

    The ``PIPELEX_METHODS_FETCH_ON_MISS`` environment variable overrides the config when set
    (``1``/``true``/``yes``/``on`` enables, ``0``/``false``/``no``/``off`` disables; an
    unrecognized value is warned about and ignored). Otherwise the answer is the config's
    ``interpreter.methods.fetch_on_miss``, defaulting to enabled when no config is set — safe to
    call from loading paths that may run before the global config exists.
    """
    raw_env = get_optional_env(METHODS_FETCH_ON_MISS_ENV_VAR)
    if raw_env is not None:
        normalized = raw_env.strip().lower()
        if normalized in _ENV_TRUTHY:
            return True
        if normalized in _ENV_FALSY:
            return False
        log.warning(
            "An environment variable holding no recognized boolean was ignored",
            fields={"env_var": METHODS_FETCH_ON_MISS_ENV_VAR, USER_ACTION_FIELD: "Set it to 1 or 0, true or false, yes or no, or on or off"},
        )
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return True
    return optional_config.interpreter.methods.fetch_on_miss


def is_fetch_ssrf_guard_enabled() -> bool:
    """Whether fetching a URL's bytes goes through the SSRF guard in this process (non-raising).

    The config's ``runtime.network.is_fetch_ssrf_guard_enabled``, defaulting to enabled when no
    config is set: a process that fetches before, or without, loading the config fails closed.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return True
    return optional_config.runtime.network.is_fetch_ssrf_guard_enabled


FETCH_MAX_BYTES_FALLBACK = 100_000_000
"""The cap a fetch reads under when no config is loaded: the default ``pipelex/pipelex.toml`` ships, which a test pins.

It is a safety floor, not a config default: an uncapped fetch of a URL a value carried is the fault the cap closes, so a
process that fetches before, or without, loading the config must still be capped.
"""


def fetch_max_bytes() -> int:
    """The most bytes fetching a URL's body reads in this process (non-raising).

    The config's ``runtime.network.max_fetch_bytes``, falling back to :data:`FETCH_MAX_BYTES_FALLBACK` when no config is
    set: a process that fetches before, or without, loading the config fails closed.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return FETCH_MAX_BYTES_FALLBACK
    return optional_config.runtime.network.max_fetch_bytes


FETCH_TIMEOUT_SECONDS_FALLBACK = 300.0
"""The longest one whole fetch takes when no config is loaded: the default ``pipelex/pipelex.toml`` ships, which a test pins.

A safety floor, as :data:`FETCH_MAX_BYTES_FALLBACK` is.
"""


def fetch_timeout_seconds() -> float:
    """The longest fetching a URL's bytes may take from its start to the last byte, redirects included (non-raising).

    The config's ``runtime.network.fetch_timeout_seconds``, falling back to :data:`FETCH_TIMEOUT_SECONDS_FALLBACK` when
    no config is set.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return FETCH_TIMEOUT_SECONDS_FALLBACK
    return optional_config.runtime.network.fetch_timeout_seconds


RUN_URL_TEXT_BYTES_FALLBACK = 500_000_000
"""The text one run loads from URLs when no config is loaded: the default ``pipelex/pipelex.toml`` ships, which a test pins.

A safety floor, as :data:`FETCH_MAX_BYTES_FALLBACK` is.
"""


def run_url_text_max_bytes() -> int:
    """The most bytes of text one run loads from the URLs its values carry, all together (non-raising).

    The config's ``runtime.network.max_run_url_text_bytes``, falling back to :data:`RUN_URL_TEXT_BYTES_FALLBACK` when no
    config is set.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return RUN_URL_TEXT_BYTES_FALLBACK
    return optional_config.runtime.network.max_run_url_text_bytes


PROMPT_MEDIA_BYTES_FALLBACK = 500_000_000
"""The images and documents one inference call loads when no config is loaded: the default ``pipelex/pipelex.toml`` ships, which a test pins.

A safety floor, as :data:`FETCH_MAX_BYTES_FALLBACK` is.
"""


def prompt_media_max_bytes() -> int:
    """The most bytes of the images and documents one inference call loads to send its model inline, all together (non-raising).

    The config's ``runtime.network.max_prompt_media_bytes``, falling back to :data:`PROMPT_MEDIA_BYTES_FALLBACK` when
    no config is set.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return PROMPT_MEDIA_BYTES_FALLBACK
    return optional_config.runtime.network.max_prompt_media_bytes


NAME_RESOLUTION_THREADS_FALLBACK = 32
"""The resolver pool's size when no config is loaded: the default ``pipelex/pipelex.toml`` ships, which a test pins."""

NAME_RESOLUTION_THREADS_PER_RUN_FALLBACK = 8
"""The most of the resolver's threads one run holds when no config is loaded: the shipped default, which a test pins."""

CALLBACK_NAME_RESOLUTION_THREADS_FALLBACK = 8
"""The threads kept for the names of the deployment's own webhooks when no config is loaded: the shipped default, which a test pins."""

NAME_RESOLUTION_TIMEOUT_SECONDS_FALLBACK = 10.0
"""The longest one name resolution takes when no config is loaded: the shipped default, which a test pins."""


def name_resolution_threads() -> int:
    """How many threads the pool that resolves outbound host names holds (non-raising).

    The config's ``runtime.network.name_resolution_threads``, falling back to :data:`NAME_RESOLUTION_THREADS_FALLBACK`
    when no config is set.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return NAME_RESOLUTION_THREADS_FALLBACK
    return optional_config.runtime.network.name_resolution_threads


def name_resolution_threads_per_run() -> int:
    """The most threads of the resolver's pool one run holds at a time (non-raising).

    The config's ``runtime.network.name_resolution_threads_per_run``, falling back to :data:`NAME_RESOLUTION_THREADS_PER_RUN_FALLBACK`
    when no config is set.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return NAME_RESOLUTION_THREADS_PER_RUN_FALLBACK
    return optional_config.runtime.network.name_resolution_threads_per_run


def callback_name_resolution_threads() -> int:
    """How many threads resolve the names of the deployment's own webhooks, apart from the runs' names (non-raising).

    The config's ``runtime.network.callback_name_resolution_threads``, falling back to :data:`CALLBACK_NAME_RESOLUTION_THREADS_FALLBACK`
    when no config is set.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return CALLBACK_NAME_RESOLUTION_THREADS_FALLBACK
    return optional_config.runtime.network.callback_name_resolution_threads


def name_resolution_timeout_seconds() -> float:
    """The longest one outbound host name resolution may take, a wait for a free resolver thread included (non-raising).

    The config's ``runtime.network.name_resolution_timeout_seconds``, falling back to
    :data:`NAME_RESOLUTION_TIMEOUT_SECONDS_FALLBACK` when no config is set.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return NAME_RESOLUTION_TIMEOUT_SECONDS_FALLBACK
    return optional_config.runtime.network.name_resolution_timeout_seconds


TABLE_READING_FALLBACK = TableReadingConfig(max_workbook_uncompressed_bytes=100_000_000, max_table_cells=2_000_000)
"""The limits a spreadsheet is read under when no config is loaded: the defaults ``pipelex/pipelex.toml`` ships, which a test pins.

A safety floor, as :data:`FETCH_MAX_BYTES_FALLBACK` is: a process that reads a table before, or without, loading the
config must still bound what a crafted workbook costs it.
"""


def table_reading_limits() -> TableReadingConfig:
    """The limits reading a spreadsheet into records is held to in this process (non-raising).

    The config's ``runtime.table_reading``, falling back to :data:`TABLE_READING_FALLBACK` when no config is set.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return TABLE_READING_FALLBACK
    return optional_config.runtime.table_reading


PDF_READING_FALLBACK = PdfReadingConfig(
    max_page_view_pixels=50_000_000,
    max_page_views_pixels=2_000_000_000,
    max_page_views_pages=5_000,
    max_embedded_image_pixels=100_000_000,
    max_embedded_images_pixels=2_000_000_000,
)
"""The limits a PDF is drawn and decoded under when no config is loaded: the defaults ``pipelex/pipelex.toml`` ships, which a test pins.

A safety floor, as :data:`TABLE_READING_FALLBACK` is: a process that reads a PDF before, or without, loading the config
must still bound the pixels a file's declared dimensions make it allocate.
"""


def pdf_reading_limits() -> PdfReadingConfig:
    """The limits drawing a PDF's pages and decoding its embedded images are held to in this process (non-raising).

    The config's ``runtime.pdf_reading``, falling back to :data:`PDF_READING_FALLBACK` when no config is set.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return PDF_READING_FALLBACK
    return optional_config.runtime.pdf_reading


DOC_GEN_LIMITS_FALLBACK = DocGenLimitsConfig(
    max_layout_cells=50_000,
    max_layout_text_bytes=10_000_000,
    max_image_pixels=50_000_000,
    max_document_image_pixels=200_000_000,
    max_image_side_pixels=3000,
    max_markdown_characters=1_000_000,
    print_reads_timeout_seconds=300,
)
"""The limits a document is laid out and printed under when no config is loaded: the defaults ``pipelex/pipelex.toml`` ships, which a test pins.

A safety floor, as :data:`TABLE_READING_FALLBACK` is: a process that lays out or prints a document before, or without,
loading the config must still bound what a run's inputs make it build.
"""


def doc_gen_limits() -> DocGenLimitsConfig:
    """The limits a `PipeDocGen` step's layout and print are held to in this process (non-raising).

    The config's ``runtime.doc_gen_limits``, falling back to :data:`DOC_GEN_LIMITS_FALLBACK` when no config is set.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return DOC_GEN_LIMITS_FALLBACK
    return optional_config.runtime.doc_gen_limits


def markdown_conversion_limits_from_config() -> MarkdownConversionConfig:
    """The limits converting Markdown to HTML outside a template render is held to in this process (non-raising).

    The resolver `RuntimeBoot` installs in `pipelex.tools.markdown.markdown_conversion_config`, read at each conversion so a
    config set later applies; :data:`MARKDOWN_CONVERSION_FALLBACK` when no config is set.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return MARKDOWN_CONVERSION_FALLBACK
    return optional_config.runtime.markdown_conversion


def crate_class_cache_max_classes() -> int:
    """The most structure classes this process keeps for the crates it loaded (`[interpreter.crate_class_cache]`); zero keeps none."""
    return get_config().interpreter.crate_class_cache.max_classes


def is_pipe_func_sandbox_hosted() -> bool:
    """Whether PipeFunc runs out-of-process in this process (non-raising; defaults to local).

    Derived from the selected execution mode: core owns ``direct`` as the one in-process mode, and by
    the seam's invariant every other mode (``daytona``, …) is a remote/sandbox
    backend that transports the customer's source rather than importing it here. So library loading
    and the PipeFunc validators gate on this: ``True`` ⇒ capture source + skip callable inspection.
    """
    return get_pipe_func_execution_mode() != DIRECT_PIPE_FUNC_EXECUTION_MODE


def is_fetched_python_refused() -> bool:
    """Whether a method package this runtime fetched by address is refused when it ships Python (non-raising).

    True in a process that runs the methods its callers send it, the API server (`IntegrationMode.runs_methods_for_callers`),
    when PipeFunc runs in-process: there a fetched package's Python is refused as a request's own Python is, with
    `pipelex.deployment.custom_code_requires_sandbox`, rather than imported into the process. A person's own tools, and
    a process booted by none, run the packages their user named; a sandbox-hosted deployment imports no method's Python.
    """
    if is_pipe_func_sandbox_hosted():
        return False
    return runs_methods_for_callers()


def runs_methods_for_callers() -> bool:
    """Whether this process runs the methods its callers send it, the API server (`IntegrationMode.runs_methods_for_callers`).

    Non-raising: a process booted by none runs its user's own methods.
    """
    integration_mode = get_optional_integration_mode()
    return integration_mode is not None and integration_mode.runs_methods_for_callers


def repeated_values_limits_from_config() -> RepeatedValuesLimits:
    """The limits a dump of a run's values is held to, `[interpreter.method_limits]` (non-raising).

    The resolver `Pipelex` installs in `pipelex.core.stuffs.repeated_values`, read at each check so a config set later
    applies; :data:`REPEATED_VALUES_FALLBACK` when no config is set.
    """
    optional_config = get_optional_config()
    if not isinstance(optional_config, PipelexConfig):
        return REPEATED_VALUES_FALLBACK
    method_limits = optional_config.interpreter.method_limits
    return RepeatedValuesLimits(max_values=method_limits.max_repeated_values, max_characters=method_limits.max_repeated_characters)
