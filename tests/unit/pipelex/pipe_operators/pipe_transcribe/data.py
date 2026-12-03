from typing import ClassVar


class LanguageTagCases:
    """Tags a PipeTranscribe's `language` takes or refuses: the well-formed BCP 47 tags of RFC 5646, and no others."""

    WELL_FORMED: ClassVar[list[str]] = [
        "en",
        "en-US",
        "zh-Hant-TW",
        "sl-rozaj-biske",
        "de-CH-1996",
        "x-acme",
        "i-klingon",
        "en-GB-oed",
        "es-419",
        "en-a-bbb",
    ]
    MALFORMED: ClassVar[list[str]] = [
        "",
        "en-",
        "en-a",
        "en-1",
        "en_US",
        "Speak French please",
        "toolongsubtag1",
    ]
