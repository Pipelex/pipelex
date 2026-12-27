"""The fixtures of the ``json`` and ``otlp`` sinks, shared by the test modules that read back what each one writes."""

from __future__ import annotations

import io
import logging
from typing import TYPE_CHECKING

import pytest
from opentelemetry.sdk._logs.export import InMemoryLogRecordExporter, SimpleLogRecordProcessor

from pipelex.system.configuration.config_loader import ConfigLoader
from pipelex.tools.log.json_log_sink import JsonLogSink
from pipelex.tools.log.log import Log
from pipelex.tools.log.log_config import LogConfig
from pipelex.tools.log.otlp_log_sink import OtlpLogSink
from pipelex.tools.misc.toml_utils import load_toml_from_path

if TYPE_CHECKING:
    from collections.abc import Iterator


@pytest.fixture
def package_log_config() -> LogConfig:
    config_dict = load_toml_from_path(ConfigLoader().pipelex_root_dir / "pipelex.toml")
    return LogConfig.model_validate(config_dict["runtime"]["log"])


@pytest.fixture
def json_log(request: pytest.FixtureRequest, caplog: pytest.LogCaptureFixture, package_log_config: LogConfig) -> Iterator[tuple[Log, io.StringIO]]:
    """A fresh ``Log`` with the json sink installed on a buffer, torn down so the root logger is left as found."""
    # pytest's ``log_level`` option restores the root logger's level at every phase boundary, undoing the
    # level ``configure`` sets from inside a fixture; the logger of the test's own module, whose lines the test
    # reads back, is enabled explicitly and ``caplog`` restores it at teardown.
    module_name = str(request.module.__name__)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    caplog.set_level(logging.INFO, logger=module_name)
    buffer = io.StringIO()
    fresh = Log()
    fresh.configure(log_config=package_log_config)
    fresh.install_sink(JsonLogSink(stream=buffer))
    try:
        yield fresh, buffer
    finally:
        fresh.reset()


@pytest.fixture
def otlp_log(
    request: pytest.FixtureRequest, caplog: pytest.LogCaptureFixture, package_log_config: LogConfig
) -> Iterator[tuple[Log, InMemoryLogRecordExporter]]:
    """A fresh ``Log`` with the otlp sink installed on an in-memory exporter, torn down so the root logger is left as found."""
    # The logger of the test's own module is enabled explicitly, as for the json sink above.
    module_name = str(request.module.__name__)  # pyright: ignore[reportUnknownMemberType, reportUnknownArgumentType]
    caplog.set_level(logging.INFO, logger=module_name)
    exporter = InMemoryLogRecordExporter()
    fresh = Log()
    fresh.configure(log_config=package_log_config)
    fresh.install_sink(OtlpLogSink(processor=SimpleLogRecordProcessor(exporter)))
    try:
        yield fresh, exporter
    finally:
        fresh.reset()
