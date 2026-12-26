"""Secrets are scrubbed and field values made injection-safe once, before any sink renders the record.

One row or test per shipped pattern family, each reading the scrubbed message and the scrubbed value of a
field, because a secret reaches a log agent through either. Field values are additionally stripped of
the control characters a caller could use to forge a line or a field separator; the message keeps its
newlines, which are the runtime's own rendering and not a caller's string.
"""

from __future__ import annotations

import json
import logging
import sys
import time
from typing import TYPE_CHECKING, Any

import pytest
from pydantic import BaseModel, field_serializer
from typing_extensions import override

from pipelex.system.configuration.config_loader import ConfigLoader
from pipelex.tools.log.console_layouts import LogLayout
from pipelex.tools.log.log import Log
from pipelex.tools.log.log_config import LogConfig, LogRedactionConfig
from pipelex.tools.log.log_fields import COLLIDING_FIELD_PREFIX, DATA_FIELD, LAYOUT_MARK
from pipelex.tools.log.log_redaction import (
    ARGUMENTS_WITHHELD_TEXT,
    CYCLE_TEXT,
    REDACTED_TEXT,
    UNRENDERABLE_PREFIX,
    make_redaction_processor,
    scrub_secrets,
)
from pipelex.tools.log.log_sink import LogSink
from pipelex.tools.misc.toml_utils import load_toml_from_path

if TYPE_CHECKING:
    from collections.abc import Iterator

    from pytest_mock import MockerFixture

FIELD_NAME = "payload"


def _package_log_config(*, is_redaction_enabled: bool = True) -> LogConfig:
    config_dict = load_toml_from_path(ConfigLoader().pipelex_root_dir / "pipelex.toml")
    redaction = {**config_dict["runtime"]["log"]["redaction"], "is_enabled": is_redaction_enabled}
    return LogConfig.model_validate({**config_dict["runtime"]["log"], "redaction": redaction})


def _record(*, text: str, value: Any = None) -> logging.LogRecord:
    """One record whose message is ``text`` and whose single field carries ``value``, or ``text`` again."""
    record = logging.LogRecord(name=__name__, level=logging.INFO, pathname="", lineno=0, msg=text, args=(), exc_info=None)
    record.payload = text if value is None else value
    return record


def _redact(*, text: str, extra_patterns: list[str] | None = None) -> tuple[str, Any]:
    """The message and the field value of one record, both carrying ``text``, after the processor ran."""
    record = _record(text=text)
    processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=extra_patterns or []))
    processor(record)
    return record.getMessage(), getattr(record, FIELD_NAME)


class _ListHandler(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.records: list[logging.LogRecord] = []

    @override
    def emit(self, record: logging.LogRecord) -> None:
        self.records.append(record)


class _ListSink(LogSink):
    def __init__(self) -> None:
        super().__init__()
        self.list_handler = _ListHandler()

    @override
    def make_handler(self) -> logging.Handler:
        return self.list_handler

    def own_records(self) -> list[logging.LogRecord]:
        return [record for record in self.list_handler.records if record.name == __name__]


class _RebuildingSink(LogSink):
    """A sink whose ``make_handler`` builds a new handler every time, the way a real one opens its target."""

    def __init__(self) -> None:
        super().__init__()
        self.builds = 0

    @override
    def make_handler(self) -> logging.Handler:
        self.builds += 1
        return _ListHandler()


class _FailingOnceSink(_ListSink):
    def __init__(self) -> None:
        super().__init__()
        self.attempts = 0

    @override
    def make_handler(self) -> logging.Handler:
        self.attempts += 1
        if self.attempts == 1:
            msg = "handler build failed"
            raise RuntimeError(msg)
        return self.list_handler


class TestLogRedaction:
    @pytest.fixture
    def fresh_log(self, caplog: pytest.LogCaptureFixture) -> Iterator[Log]:
        # pytest's ``log_level`` option restores the root logger's level at every phase boundary, undoing the
        # level ``configure`` sets from inside a fixture; the module's own logger is enabled explicitly and
        # ``caplog`` restores it at teardown.
        caplog.set_level(logging.INFO, logger=__name__)
        fresh = Log()
        try:
            yield fresh
        finally:
            fresh.reset()

    @pytest.mark.parametrize(
        ("text", "expected_message", "expected_value"),
        [
            pytest.param(
                "calling with Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.body.signature now",
                f"calling with Authorization: Bearer {REDACTED_TEXT} now",
                f"calling with Authorization: Bearer {REDACTED_TEXT} now",
                id="a_bearer_token_in_an_authorization_header_is_scrubbed",
            ),
            pytest.param(
                "x-api-key: abcd1234efgh5678ijkl",
                f"x-api-key: {REDACTED_TEXT}",
                f"x-api-key: {REDACTED_TEXT}",
                id="an_api_key_header_value_is_scrubbed",
            ),
            pytest.param(
                "x-completion-signature=0123456789abcdef0123",
                f"x-completion-signature={REDACTED_TEXT}",
                f"x-completion-signature={REDACTED_TEXT}",
                id="a_signature_header_value_is_scrubbed",
            ),
            pytest.param(
                "redirected to /callback?code=4-0AfJohXm1n2o3p4q5&state=xyz",
                f"redirected to /callback?code={REDACTED_TEXT}&state=xyz",
                f"redirected to /callback?code={REDACTED_TEXT}&state=xyz",
                id="an_oauth_code_query_parameter_is_scrubbed",
            ),
            # A class stopping at the escape leaves the tail, and the whole code when the escape falls early
            pytest.param(
                "/callback?code=4%2F0AfJohXm1n2o3p4q5&state=xyz",
                f"/callback?code={REDACTED_TEXT}&state=xyz",
                f"/callback?code={REDACTED_TEXT}&state=xyz",
                id="a_percent_encoded_oauth_code_is_scrubbed_rather_than_passed_through",
            ),
            pytest.param(
                "Set-Cookie: session=3f9a2b7c4d1e",
                f"Set-Cookie: {REDACTED_TEXT}",
                f"Set-Cookie: {REDACTED_TEXT}",
                id="a_cookie_header_value_is_scrubbed",
            ),
            pytest.param(
                "Cookie: theme=light; session=private_session_12345\nUser ada logged in",
                f"Cookie: {REDACTED_TEXT}\nUser ada logged in",
                f"Cookie: {REDACTED_TEXT}\\nUser ada logged in",
                id="every_crumb_of_a_multi_cookie_header_is_scrubbed_and_the_next_line_survives",
            ),
            pytest.param(
                '{"error_type": "PipeDefinitionError", "code": "PIPE_NOT_FOUND"}',
                '{"error_type": "PipeDefinitionError", "code": "PIPE_NOT_FOUND"}',
                '{"error_type": "PipeDefinitionError", "code": "PIPE_NOT_FOUND"}',
                id="a_json_code_entry_is_not_a_secret",
            ),
            pytest.param(
                '{"user": "ada", "password": "hunter2hunter2", "access_token": "at-9f3c"}',
                f'{{"user": "ada", "password": "{REDACTED_TEXT}", "access_token": "{REDACTED_TEXT}"}}',
                f'{{"user": "ada", "password": "{REDACTED_TEXT}", "access_token": "{REDACTED_TEXT}"}}',
                id="a_json_secret_field_is_scrubbed_and_keeps_its_shape",
            ),
            pytest.param(
                "keys sk_live_0123456789abcdef plx_sk_0123456789abcdef pk_live_0123456789abcdef bl_0123456789abcdef seen",
                f"keys sk_{REDACTED_TEXT} plx_sk_{REDACTED_TEXT} pk_{REDACTED_TEXT} bl_{REDACTED_TEXT} seen",
                f"keys sk_{REDACTED_TEXT} plx_sk_{REDACTED_TEXT} pk_{REDACTED_TEXT} bl_{REDACTED_TEXT} seen",
                id="an_api_key_prefix_is_scrubbed_wherever_it_appears",
            ),
            pytest.param(
                "ok\nstatus=200\tevent=forged\x1b[31m",
                "ok\nstatus=200\tevent=forged\x1b[31m",
                "ok\\nstatus=200\\tevent=forged\\x1b[31m",
                id="a_control_character_in_a_field_value_is_neutralised_and_the_message_keeps_its_newlines",
            ),
        ],
    )
    def test_the_message_and_the_field_value_are_both_cleaned(self, text: str, expected_message: str, expected_value: str) -> None:
        message, value = _redact(text=text)

        assert message == expected_message
        assert value == expected_value

    @pytest.mark.parametrize(
        ("text", "expected_message"),
        [
            pytest.param(
                '{"cookie": "a=b; session=private_session_12345", "path": "/x"}',
                f'{{"cookie": "{REDACTED_TEXT}", "path": "/x"}}',
                id="a_serialised_cookie_entry_is_scrubbed_up_to_its_closing_quote",
            ),
            # A raw-header family reading through the closing quote would take the JSON punctuation with it
            pytest.param(
                '{"headers": "Cookie: session=abc"}',
                f'{{"headers": "Cookie: {REDACTED_TEXT}"}}',
                id="a_cookie_header_inside_a_serialised_string_stops_at_the_string_it_is_in",
            ),
            pytest.param(
                "the cookie was set and the rest of this sentence survives",
                "the cookie was set and the rest of this sentence survives",
                id="prose_that_merely_mentions_a_cookie_is_left_alone",
            ),
            pytest.param(
                '{"password": "prefix\'private_suffix_12345", "next": "kept"}',
                f'{{"password": "{REDACTED_TEXT}", "next": "kept"}}',
                id="a_json_secret_value_holding_the_other_quote_character_is_scrubbed_whole",
            ),
            pytest.param(
                '{"access_token": "ab\\"cd_private_12345", "next": "kept"}',
                f'{{"access_token": "{REDACTED_TEXT}", "next": "kept"}}',
                id="a_json_secret_value_holding_an_escaped_quote_is_scrubbed_whole",
            ),
            pytest.param(
                repr({"password": "it's hunter2", "user": "ada"}),
                f"{{'password': \"{REDACTED_TEXT}\", 'user': 'ada'}}",
                id="a_repr_entry_whose_value_is_quoted_differently_from_its_name_is_scrubbed_whole",
            ),
            # The dash-separated spellings are the ones the providers actually issue
            pytest.param(
                "keys sk-proj-ABCDEFGHIJKLMNOPQRST and sk-ant-api03-ABCDEFGHIJKLMNOPQRST seen",
                f"keys sk-{REDACTED_TEXT} and sk-{REDACTED_TEXT} seen",
                id="a_key_is_scrubbed_by_its_prefix_spelled_with_a_dash_as_with_an_underscore",
            ),
            # A table, a column and a partition are named this way, and the family redacted them whole
            pytest.param(
                "loaded pk_customer_reference_index rows from bl_run_history_partition",
                "loaded pk_customer_reference_index rows from bl_run_history_partition",
                id="an_ordinary_identifier_that_starts_like_a_key_prefix_is_left_alone",
            ),
        ],
    )
    def test_the_message_loses_its_secrets_and_nothing_else(self, text: str, expected_message: str) -> None:
        message, _ = _redact(text=text)

        assert message == expected_message

    def test_a_configured_extra_pattern_is_scrubbed_beside_the_shipped_families(self) -> None:
        message, value = _redact(text="tenant tnt-40718 on sk_live_0123456789abcdef", extra_patterns=[r"tnt-[0-9]+"])

        assert message == f"tenant {REDACTED_TEXT} on sk_{REDACTED_TEXT}"
        assert value == f"tenant {REDACTED_TEXT} on sk_{REDACTED_TEXT}"

    def test_an_extra_pattern_the_re_module_refuses_is_a_configuration_error_naming_it(self) -> None:
        with pytest.raises(ValueError, match=r"\(unclosed"):
            LogRedactionConfig(is_enabled=True, extra_patterns=["(unclosed"])

    def test_a_secret_nested_in_a_structured_value_is_scrubbed_and_a_non_string_is_untouched(self) -> None:
        record = logging.LogRecord(name=__name__, level=logging.INFO, pathname="", lineno=0, msg="sending", args=(), exc_info=None)
        record.payload = {"sent": "Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.body.sig", "notes": ["a\nb", "sk_live_0123456789abcdef"], "attempt": 3}
        processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=[]))

        processor(record)

        assert getattr(record, FIELD_NAME) == {
            "sent": f"Authorization: Bearer {REDACTED_TEXT}",
            "notes": ["a\\nb", f"sk_{REDACTED_TEXT}"],
            "attempt": 3,
        }

    def test_a_value_that_contains_itself_is_cut_at_the_cycle_rather_than_walked_forever_or_kept_raw(self) -> None:
        """The raw container kept in the cleaned result would hand its unscrubbed strings to the sink's ``repr`` fallback."""
        cyclic: dict[str, Any] = {"token": "sk_live_0123456789abcdef"}
        cyclic["me"] = cyclic
        record = _record(text="cyclic", value=cyclic)
        processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=[]))

        processor(record)

        assert getattr(record, FIELD_NAME) == {"token": f"sk_{REDACTED_TEXT}", "me": CYCLE_TEXT}

    def test_a_mapping_entry_named_like_a_secret_loses_its_value_whatever_it_holds(self) -> None:
        """The families read a name and a value out of one string; a mapping splits them, so the key is what names the secret."""
        record = _record(
            text="sending",
            value={"Authorization": "Bearer short", "x-api-key": "k", "password": {"nested": "p"}, "code": "PIPE_NOT_FOUND", "user": "ada"},
        )
        processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=[]))

        processor(record)

        assert getattr(record, FIELD_NAME) == {
            "Authorization": REDACTED_TEXT,
            "x-api-key": REDACTED_TEXT,
            "password": REDACTED_TEXT,
            "code": "PIPE_NOT_FOUND",
            "user": "ada",
        }

    def test_a_model_is_dumped_and_an_object_is_rendered_before_the_walk_so_the_sink_meets_scrubbed_text(self) -> None:
        """The sink would dump the model and render the object after the processor ran; the processor does it first so neither escapes the scrub."""

        class Credentials(BaseModel):
            api_key: str
            note: str

        class Carrier:
            @override
            def __str__(self) -> str:
                return "carrying sk_live_0123456789abcdef"

        record = _record(
            text="sending", value={"model": Credentials(api_key="plx_sk_ABCDEFGHIJKLMNOPQRSTU", note="line\nforged"), "object": Carrier()}
        )
        processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=[]))

        processor(record)

        assert getattr(record, FIELD_NAME) == {"model": {"api_key": REDACTED_TEXT, "note": "line\\nforged"}, "object": f"carrying sk_{REDACTED_TEXT}"}

    def test_the_data_attribute_is_scrubbed_of_secrets_but_keeps_its_control_characters(self) -> None:
        """``data`` is the runtime's own rendering of a structured content, escaped by the wire sinks, so a logged prompt keeps its newlines."""
        record = _record(text="prompt", value="ignored")
        setattr(record, DATA_FIELD, {"prompt": "line one\nline two", "token": "sk_live_0123456789abcdef"})
        processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=[]))

        processor(record)

        assert getattr(record, DATA_FIELD) == {"prompt": "line one\nline two", "token": f"sk_{REDACTED_TEXT}"}

    def test_the_scrub_edits_the_record_every_handler_shares_rather_than_a_copy(self, fresh_log: Log) -> None:
        """In place, not on a copy: a handler ordered after the sink is behind the scrub instead of being handed what the sink was spared."""
        fresh_log.configure(log_config=_package_log_config())
        sink = _ListSink()
        fresh_log.install_sink(sink)
        record = _record(text="token sk_live_0123456789abcdef", value="line\nforged")

        sink.handler.handle(record)

        (delivered,) = sink.own_records()
        assert delivered is record
        assert record.getMessage() == f"token sk_{REDACTED_TEXT}"
        assert getattr(record, FIELD_NAME) == "line\\nforged"

    def test_a_sink_installed_again_after_a_reset_carries_one_redaction_processor(self, fresh_log: Log) -> None:
        """``reset`` takes back the processor ``install_sink`` put on the sink: a reused sink neither scrubs twice nor under a stale configuration."""
        sink = _ListSink()
        fresh_log.configure(log_config=_package_log_config())
        fresh_log.install_sink(sink)
        processors_after_one_install = list(sink.processors)

        fresh_log.reset()
        assert sink.processors == []
        fresh_log.configure(log_config=_package_log_config())
        fresh_log.install_sink(sink)

        assert len(sink.processors) == len(processors_after_one_install)

    def test_no_processor_is_installed_when_the_configuration_turns_redaction_off(self, fresh_log: Log) -> None:
        fresh_log.configure(log_config=_package_log_config(is_redaction_enabled=False))
        sink = _ListSink()
        fresh_log.install_sink(sink)
        record = _record(text="token sk_live_0123456789abcdef", value="line\nkept")

        sink.handler.handle(record)

        assert sink.processors == []
        assert record.getMessage() == "token sk_live_0123456789abcdef"
        assert getattr(record, FIELD_NAME) == "line\nkept"

    def test_an_exceptions_text_is_rendered_and_scrubbed_before_any_sink_reads_it(self) -> None:
        """The stdlib renders the traceback lazily into ``exc_text``; the processor renders it first, scrubbed, and every formatter reads that."""
        try:
            msg = "auth failed for sk_live_0123456789abcdef with Authorization: Bearer eyJhbGciOiJIUzI1NiJ9.body.sig"
            raise RuntimeError(msg)
        except RuntimeError:
            record = logging.LogRecord(name=__name__, level=logging.ERROR, pathname="", lineno=0, msg="failed", args=(), exc_info=sys.exc_info())
        processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=[]))

        processor(record)

        assert record.exc_info is not None
        assert record.exc_text is not None
        assert "Traceback (most recent call last)" in record.exc_text
        assert record.exc_text.endswith(f"RuntimeError: auth failed for sk_{REDACTED_TEXT} with Authorization: Bearer {REDACTED_TEXT}")
        assert logging.Formatter().format(record).endswith(record.exc_text)

    def test_an_already_rendered_exception_text_is_scrubbed_in_place(self) -> None:
        record = _record(text="failed")
        record.exc_text = "RuntimeError: key sk_live_0123456789abcdef refused"
        processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=[]))

        processor(record)

        assert record.exc_text == f"RuntimeError: key sk_{REDACTED_TEXT} refused"

    def test_a_record_whose_cleaning_fails_is_quarantined_rather_than_handed_on_raw(self, mocker: MockerFixture) -> None:
        """Redaction fails closed: whatever the walk raised, the sink meets a record with nothing of the call left on it."""
        mocker.patch("pipelex.tools.log.log_redaction._redact_record", side_effect=RecursionError("too deep"))
        try:
            msg = "key sk_live_0123456789abcdef refused"
            raise RuntimeError(msg)
        except RuntimeError:
            record = logging.LogRecord(
                name=__name__, level=logging.ERROR, pathname="", lineno=0, msg="token %s", args=("sk_live_0123456789abcdef",), exc_info=sys.exc_info()
            )
        record.payload = {"nested": "sk_live_0123456789abcdef"}
        setattr(record, DATA_FIELD, ["sk_live_0123456789abcdef"])
        record.__dict__[LAYOUT_MARK] = LogLayout.PIPE_RUN
        processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=[]))

        with pytest.raises(RecursionError):
            processor(record)

        assert record.getMessage() == "[REDACTION FAILED: RecursionError]"
        assert record.args == ()
        assert getattr(record, FIELD_NAME) == REDACTED_TEXT
        assert getattr(record, DATA_FIELD) == REDACTED_TEXT
        # A layout renders in place of the message, so one left on the record would hide the notice.
        assert LAYOUT_MARK not in record.__dict__
        assert record.exc_info is None
        assert record.exc_text is None
        assert "sk_live" not in logging.Formatter().format(record)

    def test_a_record_whose_message_cannot_be_rendered_withholds_its_arguments_and_keeps_its_scrubbed_fields(self) -> None:
        """Left as it was, the handler would fail on it and the stdlib's report would print every argument raw to stderr."""
        record = logging.LogRecord(
            name=__name__,
            level=logging.INFO,
            pathname="",
            lineno=0,
            msg="%d items for sk_live_0123456789abcdef",
            args=("plx_sk_0123456789abcdef",),
            exc_info=None,
        )
        record.payload = "sk_live_0123456789abcdef"
        processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=[]))

        processor(record)

        assert record.args == ()
        assert record.getMessage() == f"%d items for sk_{REDACTED_TEXT} {ARGUMENTS_WITHHELD_TEXT}"
        assert getattr(record, FIELD_NAME) == f"sk_{REDACTED_TEXT}"
        assert "0123456789abcdef" not in logging.Formatter().format(record)

    def test_a_field_whose_own_name_is_a_secrets_loses_its_value_whatever_it_holds(self) -> None:
        """A mapping entry named like a secret is redacted by its key; a field is the same entry one level up, on the record itself."""
        record = _record(text="login")
        record.password = 12345678
        record.Authorization = "Basic dXNlcjpwYXNz"
        record.user = "ada"
        processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=[]))

        processor(record)

        assert getattr(record, "password") == REDACTED_TEXT  # ruff: ignore[get-attr-with-constant]
        assert getattr(record, "Authorization") == REDACTED_TEXT  # ruff: ignore[get-attr-with-constant]
        assert getattr(record, "user") == "ada"  # ruff: ignore[get-attr-with-constant]

    def test_a_serialised_secret_entry_is_scrubbed_in_any_case_under_every_secret_name_and_whatever_scalar_it_holds(self) -> None:
        """Text a call rendered itself, an f-string of a dict or a third-party ``%s``, is judged by the names a mapping key is."""
        message, _ = _redact(
            text=(
                '{"Password": "hunter2", "authorization": "Basic dXNlcjpwYXNz", "refresh-token": "rt", "x_signature": "abc", '
                '"CLIENT_SECRET": 42, "api_key": true, "retries": 3, "code": "PIPE_NOT_FOUND"}'
            )
        )

        assert message == (
            f'{{"Password": "{REDACTED_TEXT}", "authorization": "{REDACTED_TEXT}", "refresh-token": "{REDACTED_TEXT}", '
            f'"x_signature": "{REDACTED_TEXT}", "CLIENT_SECRET": {REDACTED_TEXT}, "api_key": {REDACTED_TEXT}, '
            '"retries": 3, "code": "PIPE_NOT_FOUND"}'
        )

    def test_a_structured_contents_message_is_rendered_from_the_redacted_content_so_it_agrees_with_data(self, fresh_log: Log) -> None:
        """The message is the content's JSON rendering; a secret held as an object or a number is beyond what the families read back out of text."""
        log_config = _package_log_config()
        fresh_log.configure(log_config=log_config)
        sink = _ListSink()
        fresh_log.install_sink(sink)

        fresh_log.info({"password": {"nested": "hunter2"}, "pin": {"id_token": 123456789}, "user": "ada"})

        (delivered,) = sink.own_records()
        expected = {"password": REDACTED_TEXT, "pin": {"id_token": REDACTED_TEXT}, "user": "ada"}
        assert getattr(delivered, DATA_FIELD) == expected
        assert delivered.getMessage().endswith(json.dumps(expected, indent=log_config.json_logs_indent))
        assert "hunter2" not in delivered.getMessage()
        assert "123456789" not in delivered.getMessage()

    def test_a_structured_content_with_no_secret_entry_keeps_the_helpers_own_rendering(self, fresh_log: Log) -> None:
        log_config = _package_log_config()
        fresh_log.configure(log_config=log_config)
        sink = _ListSink()
        fresh_log.install_sink(sink)
        content = {"user": "ada", "tags": ["a", "b"]}

        fresh_log.info(content)

        (delivered,) = sink.own_records()
        assert getattr(delivered, DATA_FIELD) == content
        assert delivered.getMessage().endswith(json.dumps(content, indent=log_config.json_logs_indent))

    def test_a_value_that_refuses_to_render_costs_that_value_alone_and_says_nothing_of_what_it_raised(self) -> None:
        """Quarantining the record for one value would wipe the message and every innocent field beside it."""

        class Creds(BaseModel):
            token: str

            @field_serializer("token")
            def _refuse(self, token: str) -> str:
                msg = f"cannot serialise {token}"
                raise ValueError(msg)

        class Refusing:
            @override
            def __str__(self) -> str:
                msg = "refusing to render sk_live_0123456789abcdef"
                raise RuntimeError(msg)

        record = _record(text="processing", value={"creds": Creds(token="sk_live_0123456789abcdef"), "object": Refusing(), "request": "r-1"})
        processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=[]))

        processor(record)

        cleaned = getattr(record, FIELD_NAME)
        assert record.getMessage() == "processing"
        assert cleaned["request"] == "r-1"
        assert cleaned["creds"].startswith(UNRENDERABLE_PREFIX)
        assert cleaned["object"] == f"{UNRENDERABLE_PREFIX}RuntimeError]"
        assert "sk_live" not in str(cleaned)

    def test_a_sink_whose_handler_fails_to_build_is_left_without_the_redaction_processor(self, fresh_log: Log) -> None:
        """The failed sink is not recorded, so ``reset`` never reaches it; installed again, it must not carry a second processor."""
        fresh_log.configure(log_config=_package_log_config())
        sink = _FailingOnceSink()

        with pytest.raises(RuntimeError, match="handler build failed"):
            fresh_log.install_sink(sink)
        assert sink.processors == []
        fresh_log.install_sink(sink)

        assert len(sink.processors) == 1

    def test_a_cookie_value_holding_a_quote_is_removed_whole_rather_than_up_to_the_quote(self) -> None:
        """Stopping at the quote left the session cookie after it in clear, and a value may legally hold one."""
        quoted, _ = _redact(text='Cookie: session="private_session_12345"; HttpOnly')
        apostrophe, _ = _redact(text="Cookie: theme=O'Reilly; session=private_session_12345")

        assert quoted == f"Cookie: {REDACTED_TEXT}"
        assert apostrophe == f"Cookie: {REDACTED_TEXT}"

    def test_prose_that_says_cookie_before_a_colon_or_an_equals_sign_keeps_the_rest_of_its_line(self) -> None:
        """Running the value to the end of the line destroyed the sentence, and any secret a later word carried."""
        sentence, _ = _redact(text="The cookie: consent banner was shown to the user alice")
        assignment, _ = _redact(text="Reading cookie=1 and then user=alice access_token=abcdefgh12345678")

        assert sentence == "The cookie: consent banner was shown to the user alice"
        assert assignment == f"Reading cookie=1 and then user=alice access_token={REDACTED_TEXT}"

    def test_an_authorization_header_is_scrubbed_whichever_scheme_it_carries(self) -> None:
        """Basic credentials decode to a password in one step; requiring the word bearer left them in clear."""
        basic, _ = _redact(text="Authorization: Basic YWxhZGRpbjpvcGVuc2VzYW1l")
        token, _ = _redact(text="Authorization: Token abcdefgh12345678")

        assert basic == f"Authorization: Basic {REDACTED_TEXT}"
        assert token == f"Authorization: Token {REDACTED_TEXT}"

    def test_a_secret_named_in_the_plain_key_value_form_is_scrubbed_as_a_quoted_entry_is(self) -> None:
        """A query string and a form-encoded body name their secrets unquoted, which is the shape a raw request arrives in."""
        form, _ = _redact(text="form body: client_secret=s3cr3tvaluehere&grant_type=x")
        query, _ = _redact(text="https://example.test/x?access_token=abcdefgh12345678")

        assert form == f"form body: client_secret={REDACTED_TEXT}&grant_type=x"
        assert query == f"https://example.test/x?access_token={REDACTED_TEXT}"

    def test_a_field_carried_under_the_collision_prefix_is_redacted_by_the_name_the_caller_used(self) -> None:
        """A record factory that stamps ``password`` renames the caller's field, and the rename escaped the name check."""
        record = _record(text="logging in")
        setattr(record, f"{COLLIDING_FIELD_PREFIX}password", "private_credential_12345")
        processor = make_redaction_processor(config=LogRedactionConfig(is_enabled=True, extra_patterns=[]))

        processor(record)

        assert getattr(record, f"{COLLIDING_FIELD_PREFIX}password") == REDACTED_TEXT

    def test_a_pattern_that_matches_the_empty_string_is_refused_at_load(self) -> None:
        """``x*`` for ``x+`` matches at every position, which replaces every log line the process writes."""
        with pytest.raises(ValueError, match="matches the empty string"):
            LogRedactionConfig(is_enabled=True, extra_patterns=["x*"])

    def test_a_record_whose_quarantine_also_fails_is_dropped_rather_than_handed_to_the_sink(self, mocker: MockerFixture, fresh_log: Log) -> None:
        """The stack that could not take the scrub cannot always take the stripping of what it left behind."""
        mocker.patch("pipelex.tools.log.log_redaction._redact_record", side_effect=RecursionError("too deep"))
        mocker.patch("pipelex.tools.log.log_redaction.carried_attributes", side_effect=RecursionError("too deep"))
        fresh_log.configure(log_config=_package_log_config())
        sink = _ListSink()
        fresh_log.install_sink(sink)
        record = _record(text="Authorization: Bearer private_token_1234567890")

        sink.handler.handle(record)

        assert sink.own_records() == []

    def test_a_sink_installed_again_after_a_reset_builds_a_fresh_handler(self, fresh_log: Log) -> None:
        """A close is terminal for a sink that releases what it writes to, so the handler it closed must not be handed back."""
        sink = _RebuildingSink()
        fresh_log.configure(log_config=_package_log_config())
        fresh_log.install_sink(sink)
        first = sink.handler
        fresh_log.reset()
        fresh_log.configure(log_config=_package_log_config())
        fresh_log.install_sink(sink)

        assert sink.builds == 2
        assert sink.handler is not first
        # The forwarded-record filter is inserted at every install and taken off by none, so the filters
        # stacked up on the cached handler for as long as the same one came back.
        assert len(sink.handler.filters) == len(first.filters)

    @pytest.fixture
    def root_without_other_handlers(self, mocker: MockerFixture) -> None:
        """The root logger with none of the session's handlers on it, whose own sink would scrub the shared record first."""
        mocker.patch.object(logging.getLogger(), "handlers", [])

    @pytest.mark.usefixtures("root_without_other_handlers")
    def test_a_boot_that_dies_before_its_sink_arrives_writes_its_held_records_scrubbed(
        self, fresh_log: Log, capsys: pytest.CaptureFixture[str]
    ) -> None:
        """The held records reach stderr through the stdlib's last resort, and the redaction runs over each of them first."""
        fresh_log.configure(log_config=_package_log_config())
        fresh_log.warning("upstream refused: Authorization: Bearer sk_live_0123456789abcdef")
        try:
            msg = "token=sk_live_EXC0123456789abcdef"
            raise RuntimeError(msg)
        except RuntimeError:
            logging.getLogger(__name__).exception("the remote config could not be read")

        fresh_log.reset()

        captured = capsys.readouterr()
        assert "upstream refused: Authorization: Bearer" in captured.err
        assert "the remote config could not be read" in captured.err
        assert "sk_live_0123456789abcdef" not in captured.err
        assert "sk_live_EXC0123456789abcdef" not in captured.err
        assert REDACTED_TEXT in captured.err

    @pytest.mark.usefixtures("root_without_other_handlers")
    def test_a_boot_that_dies_with_redaction_turned_off_writes_its_held_records_as_they_were(
        self, fresh_log: Log, capsys: pytest.CaptureFixture[str]
    ) -> None:
        fresh_log.configure(log_config=_package_log_config(is_redaction_enabled=False))
        fresh_log.warning("upstream refused: Authorization: Bearer sk_live_0123456789abcdef")

        fresh_log.reset()

        assert "sk_live_0123456789abcdef" in capsys.readouterr().err

    def test_a_secret_entry_inside_a_tuple_is_redacted_on_the_repr_fallback(self, fresh_log: Log) -> None:
        """A cyclic content falls back to its ``repr``, and an entry holding an object is beyond the text families there."""
        fresh_log.configure(log_config=_package_log_config())
        sink = _ListSink()
        fresh_log.install_sink(sink)
        cyclic: list[Any] = [({"password": {"nested": "hunter2-cyclic"}},)]
        cyclic.append(cyclic)

        fresh_log.info(cyclic)

        (delivered,) = sink.own_records()
        message = delivered.getMessage()
        assert "hunter2-cyclic" not in message
        assert f"({{'password': '{REDACTED_TEXT}'}},)" in message

    def test_a_cookie_with_a_long_name_is_scrubbed(self) -> None:
        """A sign-in framework may write a token into the cookie's name, which makes it hundreds of characters long."""
        long_name = "nonce!" * 100
        message, _ = _redact(text=f"Cookie: {long_name}=N; theme=light")

        assert message == f"Cookie: {REDACTED_TEXT}"

    def test_a_long_text_repeating_the_word_cookie_is_scrubbed_in_a_time_that_follows_its_length(self) -> None:
        text = "cookie:" * 100_000
        started_at = time.process_time()

        scrubbed = scrub_secrets(text=text)

        assert scrubbed == text
        # Well above what it takes, so that a busy machine passes.
        assert time.process_time() - started_at < 10
