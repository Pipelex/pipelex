from enum import StrEnum


class ListedConstraint(StrEnum):
    TEMPERATURE_MUST_BE_MULTIPLIED_BY_2 = "temperature_must_be_multiplied_by_2"
    TEMPERATURE_UNSUPPORTED = "temperature_unsupported"
    MAX_TOKENS_MUST_BE_HIGH_ENOUGH = "max_tokens_must_be_high_enough"
    # The model always thinks: its provider refuses a request that turns thinking off
    THINKING_CANNOT_BE_DISABLED = "thinking_cannot_be_disabled"


class ValuedConstraint(StrEnum):
    FIXED_TEMPERATURE = "fixed_temperature"
    # The bounds of the manual thinking budget the provider accepts for the model, both inclusive
    MIN_THINKING_BUDGET = "min_thinking_budget"
    MAX_THINKING_BUDGET = "max_thinking_budget"
    # The reasoning levels the provider accepts for the model, as words of the reasoning scale (none, minimal, low,
    # medium, high, xhigh, max): a level the effort maps to that the model does not accept is clamped to the nearest one
    REASONING_LEVELS = "reasoning_levels"
    # The longest recording a transcription model takes, in seconds
    MAX_AUDIO_DURATION_SECONDS = "max_audio_duration_seconds"
    # The most entries a transcription model takes in a step's vocabulary: 0 for a model that takes no vocabulary
    MAX_VOCABULARY_ENTRIES = "max_vocabulary_entries"
    # The longest text a speech generation model speaks in one request, in characters (Unicode code points), estimated
    # for a model whose own limit is a length of audio
    MAX_CHARACTERS = "max_characters"
    # The voices a speech generation model speaks in, by the keys a step names them with
    VOICES = "voices"
    # The format a recording is converted into when a transcription model cannot read the one it is given, one of
    # `ogg`, `mp3`, `wav` and `flac` the model reads; Ogg Opus when the model reads it and names none
    CONVERSION_TARGET = "conversion_target"
