"""The MTHDS Test Corpus entry-validation gate: every entry means what its manifest claims.

Contract: ``conformance/specs/mthds-test-corpus.md`` (the cross-repo spec, kept in the ``conformance``
repo), section "Gates" → "Corpus-side: entry validation".

It drives the in-process validation engine — the one behind ``pipelex validate bundle`` — and
never a hosted API: the corpus is defined against the local runtime, and a deployed API lags
it, so an API verdict would call a correct entry invalid on the day its feature lands.

The gate runs over **every** entry regardless of tier, so an ``inference``-tier entry that
stopped validating is caught in the default suite without spending a token.
"""

import pytest

from pipelex.pipeline.exceptions import ValidateBundleError
from pipelex.pipeline.validate_bundle import validate_bundle
from pipelex.test_extras.mthds_corpus.loader import CorpusEntry, iter_entries
from pipelex.test_extras.mthds_corpus.manifest import EntryValidity

_VALID_ENTRIES = list(iter_entries(validity=EntryValidity.VALID))
_INVALID_ENTRIES = list(iter_entries(validity=EntryValidity.INVALID))


def _entry_id(entry: CorpusEntry) -> str:
    return entry.name


@pytest.mark.asyncio(loop_scope="class")
class TestMthdsCorpusEntries:
    @pytest.mark.parametrize("entry", _VALID_ENTRIES, ids=_entry_id)
    async def test_valid_entry_validates(self, entry: CorpusEntry) -> None:
        result = await validate_bundle(mthds_file_path=entry.bundle_path, library_dirs=[entry.directory])

        assert result.blueprints, f"Corpus entry '{entry.name}' produced no blueprint"

    @pytest.mark.parametrize("entry", _INVALID_ENTRIES, ids=_entry_id)
    async def test_invalid_entry_fails_with_exactly_its_declared_error(self, entry: CorpusEntry) -> None:
        """Red both ways: when the entry fails differently, and when it accidentally validates.

        An invalid entry is surgically authored to trigger exactly one error, so a widened blast
        radius (two errors now, one of them the declared one) fails here too — that is the point
        of the discipline, not an accident of the assertion.
        """
        with pytest.raises(ValidateBundleError) as raised:
            await validate_bundle(mthds_file_path=entry.bundle_path, library_dirs=[entry.directory])

        observed = [item.error_type for item in raised.value.validation_error_items()]
        assert observed == [entry.manifest.expected_error], (
            f"Corpus entry '{entry.name}' declares expected_error={entry.manifest.expected_error!r} but produced {observed!r}"
        )
