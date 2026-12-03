"""Coverage for the small protocol surfaces of :class:`PipelexMTHDSProtocol`.

Pins the refusal of the protocol's ``files`` map on ``execute`` and ``validate``, the
``extra`` rejection guard on ``execute``, the ``start`` not-implemented
contract, the ``models`` deck shaping (presets to ModelInfo, aliases/waterfalls kept
keyed by category, category filter passthrough), and the ``version`` handshake
including the missing-distribution fallback.
"""

from __future__ import annotations

from importlib import metadata
from typing import TYPE_CHECKING, Any

import pytest
from mthds.protocol.exceptions import PipelineRequestError
from mthds.protocol.models import ModelCategory as MthdsModelCategory
from mthds.protocol.problem.registry import CoreCode
from mthds.protocol.protocol import PROTOCOL_VERSION

from pipelex.cogt.models.model_listing import ModelCategory
from pipelex.errors.problem import ProblemView
from pipelex.errors.unsupported_reasons import METHOD_FILES_UNSUPPORTED_REASON
from pipelex.pipe_run.exceptions import AsyncExecutionNotEnabledError
from pipelex.pipeline.request_exceptions import PipelexRequestError
from pipelex.pipeline.runner import (
    PipelexModelDeck,
    PipelexMTHDSProtocol,
    PipelexVersionInfo,
)

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

_MODELS_PAYLOAD: dict[str, Any] = {
    "presets": {
        "llm": [{"name": "smart_llm"}, {"name": "cheap_llm"}],
        "extract": [{"name": "doc_extractor"}],
    },
    "aliases": {
        "llm": {"best": "smart_llm"},
        "extract": {"ocr": "doc_extractor"},
    },
    "waterfalls": {
        "llm": {"main_chain": ["smart_llm", "cheap_llm"]},
        "extract": {},
    },
}


def _assert_the_files_map_refusal(*, error: PipelineRequestError) -> None:
    """The refusal of a `files` map: `request.unsupported` on the field `files`, with the local runtime's reason."""
    assert isinstance(error, PipelexRequestError)
    assert error.field == "files"
    problem = error.to_problem(view=ProblemView.CALLER)
    assert problem.code == CoreCode.REQUEST_UNSUPPORTED
    assert problem.model_dump(mode="json")["params"] == {"field": "files", "reason": METHOD_FILES_UNSUPPORTED_REASON}


# The protocol's categories whose models no family of this runtime serves yet: its model listing holds no such category.
_CATEGORIES_WITHOUT_MODELS = {MthdsModelCategory.TRANSCRIPTION, MthdsModelCategory.SPEECH_GEN}


@pytest.mark.asyncio(loop_scope="class")
class TestRunnerProtocolSurfaces:
    async def test_execute_rejects_extra_args_listing_keys_sorted(self) -> None:
        """The extra guard fires before any setup — no mocking needed — and names
        the offending keys in sorted order.
        """
        runner = PipelexMTHDSProtocol()

        with pytest.raises(PipelineRequestError) as exc_info:
            await runner.execute(pipe_code="any_pipe", extra={"zed": 1, "abc": 2})

        assert isinstance(exc_info.value, PipelexRequestError)
        assert exc_info.value.message == "The local runtime defines no extension args; got ['abc', 'zed']."
        assert exc_info.value.problem.code == CoreCode.REQUEST_UNSUPPORTED
        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.REQUEST_UNSUPPORTED

    async def test_validate_rejects_blank_graph_pipe_code_extra(self) -> None:
        """A blank explicit graph target must not silently fall back to main_pipe."""
        runner = PipelexMTHDSProtocol()

        with pytest.raises(PipelineRequestError) as exc_info:
            await runner.validate(
                mthds_contents=['domain = "blank_graph_target"'],
                extra={"graph_pipe_code": "   "},
            )

        assert isinstance(exc_info.value, PipelexRequestError)
        assert exc_info.value.message == "validate extra 'graph_pipe_code' must not be blank when provided."
        assert exc_info.value.field == "extra.graph_pipe_code"
        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.REQUEST_INVALID

    async def test_execute_refuses_a_method_given_as_the_protocol_s_files_map(self) -> None:
        """The local runtime takes a method as `mthds_contents` or its library directories, and refuses the map unread."""
        runner = PipelexMTHDSProtocol()

        with pytest.raises(PipelineRequestError) as exc_info:
            await runner.execute(pipe_code="any_pipe", files={"main.mthds": 'domain = "files_map"'})

        _assert_the_files_map_refusal(error=exc_info.value)

    async def test_validate_refuses_a_method_given_as_the_protocol_s_files_map(self) -> None:
        runner = PipelexMTHDSProtocol()

        with pytest.raises(PipelineRequestError) as exc_info:
            await runner.validate(files={"main.mthds": 'domain = "files_map"'}, mthds_contents=['domain = "files_map"'])

        _assert_the_files_map_refusal(error=exc_info.value)

    async def test_an_empty_files_map_is_no_method_and_is_not_refused(self) -> None:
        """An empty map sends nothing: the call goes on to its next guard, here the extension args one."""
        runner = PipelexMTHDSProtocol()

        with pytest.raises(PipelexRequestError) as exc_info:
            await runner.execute(pipe_code="any_pipe", files={}, extra={"abc": 1})

        assert exc_info.value.field == "extra"

    async def test_validate_without_mthds_contents_is_an_invalid_request(self) -> None:
        runner = PipelexMTHDSProtocol()

        with pytest.raises(PipelexRequestError) as exc_info:
            await runner.validate()

        assert exc_info.value.field == "mthds_contents"
        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.REQUEST_INVALID

    async def test_start_raises_not_implemented_pointing_at_execute(self) -> None:
        """The local runtime does not implement async start; the message redirects to execute."""
        runner = PipelexMTHDSProtocol()

        with pytest.raises(AsyncExecutionNotEnabledError) as exc_info:
            await runner.start(pipe_code="any_pipe")

        assert exc_info.value.to_problem(view=ProblemView.CALLER).code == CoreCode.RUNTIME_UNSUPPORTED
        assert "execute" in str(exc_info.value)
        assert "not implemented by the local runtime" in str(exc_info.value)

    async def test_models_shapes_deck_and_keeps_aliases_and_waterfalls_keyed_by_category(self, mocker: MockerFixture) -> None:
        """Each preset becomes one ModelInfo typed by its category; aliases and
        waterfalls stay keyed by category (no flattening, so the same alias name in
        two categories can't collide); no filter = categories None.
        """
        list_models_mock = mocker.patch("pipelex.pipeline.runner.list_models", return_value=_MODELS_PAYLOAD)
        runner = PipelexMTHDSProtocol()

        deck = await runner.models()

        assert isinstance(deck, PipelexModelDeck)
        model_entries = {(model_info.name, model_info.type) for model_info in deck.models}
        assert model_entries == {
            ("smart_llm", MthdsModelCategory.LLM),
            ("cheap_llm", MthdsModelCategory.LLM),
            ("doc_extractor", MthdsModelCategory.EXTRACT),
        }
        assert deck.aliases == {"llm": {"best": "smart_llm"}, "extract": {"ocr": "doc_extractor"}}
        assert deck.waterfalls == {"llm": {"main_chain": ["smart_llm", "cheap_llm"]}, "extract": {}}
        list_models_mock.assert_called_once_with(categories=None)

    async def test_models_lists_a_judgment_preset_typed_judgment(self, mocker: MockerFixture) -> None:
        """A judgment preset is an entry of the flat list typed `judgment`, beside the other categories,
        and its aliases still travel under the category-keyed routing extension.
        """
        payload: dict[str, Any] = {
            "presets": {"llm": [{"name": "smart_llm"}], "judgment": [{"name": "strict_verdict"}]},
            "aliases": {"llm": {"best": "smart_llm"}, "judgment": {"default-judgment": "strict_verdict"}},
            "waterfalls": {"llm": {}, "judgment": {}},
        }
        mocker.patch("pipelex.pipeline.runner.list_models", return_value=payload)
        runner = PipelexMTHDSProtocol()

        deck = await runner.models()

        assert [(model_info.name, model_info.type) for model_info in deck.models] == [
            ("smart_llm", MthdsModelCategory.LLM),
            ("strict_verdict", MthdsModelCategory.JUDGMENT),
        ]
        assert deck.model_dump(mode="json")["models"][1] == {"name": "strict_verdict", "type": "judgment"}
        assert deck.aliases["judgment"] == {"default-judgment": "strict_verdict"}

    @pytest.mark.parametrize("listing_category", list(ModelCategory))
    async def test_models_types_every_listing_category_by_the_protocol_member_of_its_name(
        self,
        mocker: MockerFixture,
        listing_category: ModelCategory,
    ) -> None:
        """Every category the model listing serves has a protocol category of the same name, so none of
        its presets is left out of the flat list or typed by an invented value.
        """
        payload: dict[str, Any] = {
            "presets": {listing_category: [{"name": "some_preset"}]},
            "aliases": {listing_category: {}},
            "waterfalls": {listing_category: {}},
        }
        mocker.patch("pipelex.pipeline.runner.list_models", return_value=payload)
        runner = PipelexMTHDSProtocol()

        deck = await runner.models()

        assert [(model_info.name, model_info.type) for model_info in deck.models] == [("some_preset", MthdsModelCategory(listing_category))]

    @pytest.mark.parametrize("protocol_category", sorted(_CATEGORIES_WITHOUT_MODELS))
    async def test_models_category_filter_of_a_family_without_models_is_an_empty_deck(
        self,
        mocker: MockerFixture,
        protocol_category: MthdsModelCategory,
    ) -> None:
        """A category the protocol names and no model of this runtime serves answers an empty deck, never asking the listing."""
        list_models_mock = mocker.patch("pipelex.pipeline.runner.list_models")
        runner = PipelexMTHDSProtocol()

        deck = await runner.models(category=protocol_category)

        list_models_mock.assert_not_called()
        assert deck == PipelexModelDeck(models=[], aliases={}, waterfalls={})

    @pytest.mark.parametrize("protocol_category", [category for category in MthdsModelCategory if category not in _CATEGORIES_WITHOUT_MODELS])
    async def test_models_category_filter_translates_to_listing_enum(
        self,
        mocker: MockerFixture,
        protocol_category: MthdsModelCategory,
    ) -> None:
        """Each protocol-level category filter reaches list_models as the model listing's member of the same name."""
        one_category_payload: dict[str, Any] = {
            "presets": {protocol_category: [{"name": "some_preset"}]},
            "aliases": {protocol_category: {"best": "some_preset"}},
            "waterfalls": {protocol_category: {}},
        }
        list_models_mock = mocker.patch("pipelex.pipeline.runner.list_models", return_value=one_category_payload)
        runner = PipelexMTHDSProtocol()

        deck = await runner.models(category=protocol_category)

        list_models_mock.assert_called_once_with(categories=[ModelCategory(protocol_category)])
        assert isinstance(deck, PipelexModelDeck)
        assert [(model_info.name, model_info.type) for model_info in deck.models] == [("some_preset", protocol_category)]
        assert deck.aliases == {protocol_category: {"best": "some_preset"}}
        assert deck.waterfalls == {protocol_category: {}}

    async def test_version_reports_installed_distribution(self, mocker: MockerFixture) -> None:
        """All three implementation version fields carry the installed pipelex version,
        alongside the protocol version and implementation name.
        """
        version_mock = mocker.patch("pipelex.pipeline.runner.metadata.version", return_value="9.8.7")
        runner = PipelexMTHDSProtocol()

        version_info = await runner.version()

        assert isinstance(version_info, PipelexVersionInfo)
        assert version_info.protocol_version == PROTOCOL_VERSION
        assert version_info.runner_version == "9.8.7"
        assert version_info.implementation == "pipelex"
        assert version_info.implementation_version == "9.8.7"
        assert version_info.runtime_version == "9.8.7"
        version_mock.assert_called_once_with("pipelex")

    async def test_version_falls_back_to_unknown_when_distribution_missing(self, mocker: MockerFixture) -> None:
        """A source checkout without an installed distribution must not break version()."""
        mocker.patch("pipelex.pipeline.runner.metadata.version", side_effect=metadata.PackageNotFoundError("pipelex"))
        runner = PipelexMTHDSProtocol()

        version_info = await runner.version()

        assert isinstance(version_info, PipelexVersionInfo)
        assert version_info.protocol_version == PROTOCOL_VERSION
        assert version_info.runner_version == "unknown"
        assert version_info.implementation == "pipelex"
        assert version_info.implementation_version == "unknown"
        assert version_info.runtime_version == "unknown"
