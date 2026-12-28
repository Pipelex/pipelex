"""What a span records of a content: what its destinations take of it, and the question asked before it is written."""

import pytest

from pipelex.system.telemetry.span_content import SpanContentCapture, make_span_content, scoped_span_content_tally
from pipelex.system.telemetry.telemetry_config import (
    LangfuseConfig,
    OtlpExporterConfig,
    PostHogConfig,
    PostHogMode,
    PostHogTracingCaptureConfig,
    PostHogTracingConfig,
    TelemetryConfig,
)
from pipelex.system.telemetry.telemetry_manager import TelemetryManager
from pipelex.system.work_policy import WorkMeasure, WorkPlace
from tests.helpers.recording_work_policy import REFUSAL, recording_work_policy

_WHOLE = SpanContentCapture(is_captured=True)
_OTLP = OtlpExporterConfig(name="traces", endpoint="https://traces.example.test/v1/traces")


def _record(*, content: str, capture: SpanContentCapture = _WHOLE) -> str | None:
    return make_span_content(capture=capture, measure=lambda: len(content), write=lambda: content)


class TestSpanContent:
    @pytest.mark.parametrize(
        ("topic", "content_captured", "otlp", "langfuse_enabled", "expected"),
        [
            ("a PostHog stream that redacts content", False, [], False, SpanContentCapture(is_captured=False, max_length=100)),
            ("a PostHog stream that cuts content", True, [], False, SpanContentCapture(is_captured=True, max_length=100)),
            ("an exporter beside it", False, [_OTLP], False, _WHOLE),
            ("Langfuse beside it", False, [], True, _WHOLE),
        ],
    )
    def test_the_capture_is_what_the_configured_destinations_take(
        self, topic: str, content_captured: bool, otlp: list[OtlpExporterConfig], langfuse_enabled: bool, expected: SpanContentCapture
    ) -> None:
        manager = TelemetryManager.__new__(TelemetryManager)
        manager.telemetry_config = TelemetryConfig(
            custom_posthog=PostHogConfig(
                mode=PostHogMode.IDENTIFIED,
                user_id="operator",
                api_key="phc_test",
                tracing=PostHogTracingConfig(enabled=True, capture=PostHogTracingCaptureConfig(content=content_captured, content_max_length=100)),
            ),
            otlp=otlp,
            langfuse=LangfuseConfig(enabled=langfuse_enabled),
        )

        assert manager.span_content_capture == expected, topic

    def test_a_content_no_destination_takes_is_neither_written_nor_asked_about(self) -> None:
        def never() -> str:
            msg = "written for nobody"
            raise AssertionError(msg)

        with recording_work_policy() as policy:
            recorded = make_span_content(capture=SpanContentCapture(is_captured=False), measure=lambda: 1, write=never)

        assert recorded is None
        assert policy.requests == []

    @pytest.mark.parametrize(("content", "recorded"), [("abcd", "abcd"), ("abcdefgh", "abcde")])
    def test_a_content_is_cut_one_character_past_the_length_its_exporter_cuts_it_at(self, content: str, recorded: str) -> None:
        """The exporter still finds it too long, so it marks the cut as it does for a whole content."""
        assert _record(content=content, capture=SpanContentCapture(is_captured=True, max_length=4)) == recorded

    def test_the_run_s_contents_add_up_and_a_refused_one_is_replaced_by_the_refusal(self) -> None:
        with recording_work_policy(limits={WorkPlace.SPAN_CONTENT: 10}) as policy, scoped_span_content_tally():
            assert _record(content="abcdef") == "abcdef"
            with scoped_span_content_tally():
                refused = _record(content="ghijkl")
            assert _record(content="mn") == "mn"

        assert refused is not None
        assert REFUSAL.reason in refused
        assert REFUSAL.advice in refused
        assert "ghijkl" not in refused
        # A refused content is not held, so it does not count for the next one.
        assert policy.amounts_at(place=WorkPlace.SPAN_CONTENT, measure=WorkMeasure.CHARACTERS) == [6, 12, 8]

    def test_a_cut_content_is_asked_about_whole_and_then_counts_what_the_span_holds_of_it(self) -> None:
        capture = SpanContentCapture(is_captured=True, max_length=4)

        with recording_work_policy(limits={WorkPlace.SPAN_CONTENT: 105}) as policy, scoped_span_content_tally():
            recorded = [_record(content="a" * 100, capture=capture) for _ in range(3)]

        assert recorded[:2] == ["aaaaa", "aaaaa"]
        assert recorded[2] is not None
        assert REFUSAL.reason in recorded[2]
        assert policy.amounts_at(place=WorkPlace.SPAN_CONTENT, measure=WorkMeasure.CHARACTERS) == [100, 105, 110]
