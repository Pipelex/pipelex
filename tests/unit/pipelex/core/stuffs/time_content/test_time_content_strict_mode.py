import datetime

import pytest
from pydantic import BaseModel, ValidationError

from pipelex.core.stuffs.time_content import TimeContent


class TestTimeContentStrictMode:
    """Structured outputs are validated in strict mode, so a live `PipeLLM` must still land a `Time`.

    Instructor validates every LLM response with `strict=True`, and a `mode="before"` validator
    forfeits pydantic's strict-JSON acceptance of ISO strings — so the validator must return a real
    `time` object. These cases pin the exact live-run failure and both strict flavours.
    """

    def test_strict_json_preserves_offset(self):
        """The reported failure: `'14:00:00+00:00'` refused with `time_type` under strict JSON."""
        content = TimeContent.model_validate_json('{"time": "14:00:00+00:00"}', strict=True)
        assert content.time.utcoffset() == datetime.timedelta(0)
        assert content.rendered_plain() == "14:00:00+00:00"

    @pytest.mark.parametrize(
        ("iso_time", "expected"),
        [
            ("14:00:00Z", datetime.time(14, 0, tzinfo=datetime.UTC)),
            ("14:00:00z", datetime.time(14, 0, tzinfo=datetime.UTC)),  # RFC 3339 calls the two spellings equivalent
            ("15:40:00.500", datetime.time(15, 40, 0, 500000)),
            ("15:40:00,500", datetime.time(15, 40, 0, 500000)),  # ISO's other fraction separator
            ("15:40:00+02:00", datetime.time(15, 40, tzinfo=datetime.timezone(datetime.timedelta(hours=2)))),
            ("15:40:00+02", datetime.time(15, 40, tzinfo=datetime.timezone(datetime.timedelta(hours=2)))),  # hour-only offset
            ("15:40", datetime.time(15, 40)),
        ],
    )
    def test_strict_json_iso_variants(self, iso_time: str, expected: datetime.time):
        """`Z` suffix, fractional seconds and offsets are all shapes a model legitimately answers."""
        content = TimeContent.model_validate_json(f'{{"time": "{iso_time}"}}', strict=True)
        assert content.time == expected

    def test_strict_python_mode(self):
        """Instructor modes that validate an already-parsed dict go through strict Python validation."""
        content = TimeContent.model_validate({"time": "14:00:00"}, strict=True)
        assert content.time == datetime.time(14, 0)

    def test_strict_json_list_wrapper(self):
        """The generated `ListOf...` wrapper validates its items the same way."""

        class ListOfTimeContent(BaseModel):
            items: list[TimeContent]

        wrapper = ListOfTimeContent.model_validate_json('{"items": [{"time": "09:00:00"}, {"time": "14:00:00+00:00"}]}', strict=True)
        assert [item.time.hour for item in wrapper.items] == [9, 14]

    def test_strict_accepts_real_objects(self):
        """The `--mock-inputs` path supplies real objects; they must pass through untouched."""
        content = TimeContent.model_validate({"time": datetime.time(15, 40)}, strict=True)
        assert content.time == datetime.time(15, 40)

    @pytest.mark.parametrize(
        "payload",
        [
            {"time": 56400},
            {"time": "56400"},
            {"time": "+56400"},
            {"time": "56400.0"},
            {"time": "5.64e4"},
        ],
    )
    def test_rejections_hold_in_both_modes(self, payload: dict[str, object]):
        """Every guard must fire under strict validation exactly as it does under lax.

        The message is asserted because it is the numeric guard's whole remaining purpose: the
        extended-form pin would reject these anyway, so what the guard buys is naming the mistake
        (an epoch count) instead of reporting a generic malformed-ISO string.
        """
        with pytest.raises(ValidationError, match="never a number"):
            TimeContent.model_validate(payload)
        with pytest.raises(ValidationError, match="never a number"):
            TimeContent.model_validate(payload, strict=True)

    def test_datetime_is_rejected_in_both_modes(self):
        """A datetime carries a date — that belongs to Date, and the message must say so."""
        payload = {"time": datetime.datetime(2026, 7, 10, 15, 40)}
        with pytest.raises(ValidationError, match="not a datetime"):
            TimeContent.model_validate(payload)
        with pytest.raises(ValidationError, match="not a datetime"):
            TimeContent.model_validate(payload, strict=True)

    @pytest.mark.parametrize("end_of_day", ["24:00", "24:00:00", "24:00:00+02:00"])
    def test_end_of_day_24h_is_rejected(self, end_of_day: str):
        """ISO 24:00 names the NEXT day's midnight — a time of day alone cannot carry that.

        It must be rejected explicitly rather than left to the parser: Python 3.14 silently returns
        00:00 for it (3.11-3.13 raise), which would move the value back a full day on part of the
        supported interpreter range.
        """
        with pytest.raises(ValidationError, match="end-of-day"):
            TimeContent.model_validate({"time": end_of_day}, strict=True)

    @pytest.mark.parametrize("out_of_range_offset", ["15:40:00+02:60", "15:40:00-02:99"])
    def test_out_of_range_offset_minutes_are_rejected(self, out_of_range_offset: str):
        """Offset components are summed into a timedelta, so nothing downstream range-checks the minutes:
        `+02:60` would arrive as a silent `+03:00`, a stated offset turned into a different one.
        """
        with pytest.raises(ValidationError, match="extended ISO 8601"):
            TimeContent.model_validate({"time": out_of_range_offset}, strict=True)

    @pytest.mark.parametrize("basic_form", ["154000+00:00", "1540Z", "154000.5+02:00", "15:40:00+0200", " 15:40:00"])
    def test_basic_format_is_rejected(self, basic_form: str):
        """A `Time` accepts the extended form only, whatever path it arrives by — a compact string
        carrying a suffix escapes the numeric guard, so the shape pin is what refuses it.
        """
        with pytest.raises(ValidationError, match="extended ISO 8601"):
            TimeContent.model_validate({"time": basic_form}, strict=True)

    def test_malformed_string_names_the_expectation(self):
        """A string that is neither epoch-shaped nor ISO must fail with a message naming the expectation."""
        with pytest.raises(ValidationError, match="ISO 8601"):
            TimeContent.model_validate({"time": "not-a-time"}, strict=True)
