import datetime

from pipelex.core.stuffs.time_content import TimeContent


class TestTimeContent:
    """TimeContent fidelity rules: ISO time of day, offset kept when stated, never a number."""

    def test_iso_string_round_trip(self):
        content = TimeContent(time="15:40:00")  # pyright: ignore[reportArgumentType] — pydantic lax ISO parsing is the point
        assert content.time == datetime.time(15, 40)
        assert content.rendered_plain() == "15:40:00"
        assert TimeContent.model_validate(content.model_dump(mode="json")) == content

    def test_offset_is_preserved(self):
        content = TimeContent(time="15:40:00+02:00")  # pyright: ignore[reportArgumentType]
        assert content.time.utcoffset() == datetime.timedelta(hours=2)
        assert content.rendered_plain() == "15:40:00+02:00"
        assert TimeContent.model_validate(content.model_dump(mode="json")) == content
