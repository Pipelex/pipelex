from typing import Any, ClassVar


class KajsonJsonCases:
    # Each case is (id, value as a plain JSON parser reads it from kajson's JSON, the plain data kajson encoded).
    PARSED_TO_PLAIN: ClassVar[list[tuple[str, Any, Any]]] = [
        (
            "marker_removed",
            {"__class__": "Address", "__module__": "some.module", "city": "Paris"},
            {"city": "Paris"},
        ),
        (
            "escaped_class_key_restored",
            {"plain": "kept", "__kajson_escaped__": [["__class__", {"text": "hello"}]]},
            {"plain": "kept", "__class__": {"text": "hello"}},
        ),
        (
            "escaped_module_key_restored",
            {"plain": "kept", "__kajson_escaped__": [["__module__", "a value"]]},
            {"plain": "kept", "__module__": "a value"},
        ),
        (
            "escaped_escape_key_restored",
            {"plain": "kept", "__kajson_escaped__": [["__kajson_escaped__", "named like the entry"]]},
            {"plain": "kept", "__kajson_escaped__": "named like the entry"},
        ),
        (
            "every_reserved_key_restored",
            {
                "plain": "kept",
                "__kajson_escaped__": [["__class__", "one"], ["__module__", "two"], ["__kajson_escaped__", "three"]],
            },
            {"plain": "kept", "__class__": "one", "__module__": "two", "__kajson_escaped__": "three"},
        ),
        (
            "marker_removed_and_escaped_keys_restored_on_one_object",
            {
                "__class__": "Holder",
                "__module__": "some.module",
                "name": "x",
                "__kajson_escaped__": [["__class__", "data"], ["__module__", "more data"]],
            },
            {"name": "x", "__class__": "data", "__module__": "more data"},
        ),
        (
            "nested_in_dicts",
            {
                "outer": {
                    "inner": {"__class__": "Leaf", "__module__": "some.module", "leaf": 42},
                    "__kajson_escaped__": [["__class__", "inner data"]],
                },
            },
            {"outer": {"inner": {"leaf": 42}, "__class__": "inner data"}},
        ),
        (
            "nested_in_lists",
            [
                {"__class__": "Item", "__module__": "some.module", "item": 1},
                [{"item": 2, "__kajson_escaped__": [["__module__", "listed"]]}],
            ],
            [{"item": 1}, [{"item": 2, "__module__": "listed"}]],
        ),
        (
            "restored_values_walked",
            {
                "__kajson_escaped__": [
                    [
                        "__class__",
                        {
                            "marked": {"__class__": "Leaf", "__module__": "some.module", "leaf": 1},
                            "__kajson_escaped__": [["__module__", "deep"]],
                        },
                    ],
                ],
            },
            {"__class__": {"marked": {"leaf": 1}, "__module__": "deep"}},
        ),
        (
            "lone_class_key_kept",
            {"__class__": "no module beside it", "name": "x"},
            {"__class__": "no module beside it", "name": "x"},
        ),
        (
            "entry_not_a_list_kept",
            {"__kajson_escaped__": "not a list", "name": "x"},
            {"__kajson_escaped__": "not a list", "name": "x"},
        ),
        (
            "entry_with_a_key_kajson_does_not_reserve_kept",
            {"__kajson_escaped__": [["name", "y"]], "name": "x"},
            {"__kajson_escaped__": [["name", "y"]], "name": "x"},
        ),
        (
            "entry_with_a_repeated_key_kept",
            {"__kajson_escaped__": [["__class__", "one"], ["__class__", "two"]]},
            {"__kajson_escaped__": [["__class__", "one"], ["__class__", "two"]]},
        ),
        (
            "entry_clashing_with_a_key_held_kept",
            {"__class__": "held", "__kajson_escaped__": [["__class__", "escaped"]]},
            {"__class__": "held", "__kajson_escaped__": [["__class__", "escaped"]]},
        ),
        (
            "scalar_returned_as_is",
            "just a string",
            "just a string",
        ),
        (
            "date_markers_read_as_iso_strings",
            {
                "day": {"date": "2024-01-02", "__class__": "date", "__module__": "datetime"},
                "hour": {"time": "03:04:05.000000", "tzinfo": None, "utcoffset": None, "__class__": "time", "__module__": "datetime"},
                "moment": {
                    "datetime": "2024-01-02 03:04:05.000000",
                    "tzinfo": None,
                    "utcoffset": None,
                    "__class__": "datetime",
                    "__module__": "datetime",
                },
            },
            {"day": "2024-01-02", "hour": "03:04:05", "moment": "2024-01-02T03:04:05"},
        ),
    ]

    # Date, datetime and time markers whose values kajson's parsers refuse: each stays its fields, its marker off.
    # Each case is (id, marker).
    MALFORMED_DATE_MARKERS: ClassVar[list[tuple[str, dict[str, Any]]]] = [
        ("unparseable_datetime", {"__class__": "datetime", "__module__": "datetime", "datetime": "not a date"}),
        ("time_without_fraction", {"__class__": "time", "__module__": "datetime", "time": "12:00:00"}),
        (
            "time_offset_overflow",
            {"__class__": "time", "__module__": "datetime", "time": "12:00:00.000000", "tzinfo": None, "utcoffset": 1e20},
        ),
        (
            "datetime_offset_overflow",
            {"__class__": "datetime", "__module__": "datetime", "datetime": "2020-01-01 00:00:00.000000", "tzinfo": "UTC", "utcoffset": 1e20},
        ),
        (
            "zone_name_too_long",
            {"__class__": "datetime", "__module__": "datetime", "datetime": "2020-01-01 00:00:00.000000", "tzinfo": "a" * 256, "utcoffset": None},
        ),
    ]

    # Plain data holding kajson's reserved keys as its own, at several depths: kajson writes it and reads it back as is.
    DATA_WITH_RESERVED_KEYS: ClassVar[dict[str, Any]] = {
        "__class__": {"text": "hello"},
        "plain": {"text": "kept"},
        "items": [{"__module__": "listed", "value": 1}, {"__kajson_escaped__": [["__class__", "looks like an entry"]]}],
        "nested": {"__class__": "a", "__module__": "b", "__kajson_escaped__": "c"},
    }
