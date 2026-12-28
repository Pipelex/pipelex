import json

from pipelex.tools.misc.json_size import JsonSize, json_size_of


class TestJsonSize:
    def test_a_value_counts_itself_what_it_holds_and_its_texts(self):
        assert json_size_of(value="note") == JsonSize(values=1, characters=4)
        assert json_size_of(value=None) == JsonSize(values=1, characters=0)
        assert json_size_of(value={"title": "note", "lines": ["one", 2, None]}) == JsonSize(values=6, characters=5 + 4 + 5 + 3)

    def test_a_shared_part_counts_at_each_place(self):
        """JSON has no references, so a part held twice is written twice."""
        shared = {"title": "note"}
        value = {"first": shared, "second": shared}
        assert json_size_of(value=value) == json_size_of(value=json.loads(json.dumps(value)))
