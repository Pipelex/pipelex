"""Integration tests for PipeImgGen.validate_inputs_static against Google image model rules.

Google image models historically had no `rules` block in the deck, so
`_validate_param_support_against_model_rules` silently skipped them and an
unsupported aspect ratio or size only failed at runtime. These tests verify the
gap is closed: with the Gemini taxonomies in `google.toml`, bad (aspect_ratio,
size) combinations raise a PipeValidationError at blueprint-load time.

Uses a routing-override fixture (mirroring the openai variant in
test_pipe_img_gen_blueprint_validation.py) to force model handles to resolve to
the google backend TOML, whose rules carry the current taxonomies.
"""

from __future__ import annotations

from typing import Callable, Iterator

import pytest
from pydantic import ValidationError

from pipelex.cogt.img_gen.img_gen_job_components import AspectRatio
from pipelex.cogt.model_backends.model_type import ModelType
from pipelex.core.concepts.native.concept_native import NativeConceptCode
from pipelex.core.pipes.exceptions import PipeValidationError
from pipelex.pipe_machinery.pipe_factory import PipeFactory
from pipelex.pipe_operators.img_gen.pipe_img_gen import PipeImgGen
from pipelex.pipe_operators.img_gen.pipe_img_gen_blueprint import PipeImgGenBlueprint
from pipelex.runtime_hub import get_model_deck
from tests.integration.pipelex.fixtures.combo_fixtures import cleanup_routing, setup_routing_for_backend


@pytest.fixture(scope="class")
def pipelex_routed_to_google() -> Iterator[None]:
    """Reload Pipelex with routing forced to the google backend so img-gen rules
    come from the google TOML (Gemini taxonomies) rather than the gateway one.
    """
    monkeypatch, temp_dir = setup_routing_for_backend("google")

    yield

    cleanup_routing(monkeypatch, temp_dir)


def _require_google_rules(model_handle: str) -> None:
    spec = get_model_deck().get_optional_inference_model(model_handle=model_handle, model_type=ModelType.IMG_GEN)
    if spec is None or spec.rules is None:
        pytest.skip(f"{model_handle} not available with rules in current deck routing")


@pytest.mark.usefixtures("pipelex_routed_to_google")
class TestPipeImgGenGoogleBlueprintValidation:
    """Static validation of PipeImgGen (aspect_ratio, size) against Google deck rules."""

    @pytest.mark.parametrize(
        ("model", "params", "expected_in_message"),
        [
            pytest.param("nano-banana", {"aspect_ratio": AspectRatio.LANDSCAPE_4_1}, "landscape_4_1", id="gemini_2_5_has_no_banner_ratio"),
            pytest.param("nano-banana", {"size": "2k"}, "nano-banana", id="gemini_2_5_is_1k_only"),
            pytest.param("nano-banana-2", {"size": "2000x2000"}, "2048x2048", id="gemini_3_flash_grid_miss_suggests_the_nearest_cell"),
            pytest.param("nano-banana-2-lite", {"size": "4k"}, "nano-banana-2-lite", id="gemini_3_flash_lite_is_1k_only"),
        ],
    )
    def test_unsupported_parameter_raises(
        self,
        load_empty_library: Callable[[], str],
        model: str,
        params: dict[str, object],
        expected_in_message: str,
    ) -> None:
        """An aspect ratio or a size the model's rules do not publish fails at blueprint load."""
        load_empty_library()
        _require_google_rules(model)

        blueprint = PipeImgGenBlueprint.model_validate(
            {
                "description": "Bad config: a parameter the model does not support",
                "model": model,
                "output": NativeConceptCode.IMAGE,
                "prompt": "A test prompt",
                **params,
            }
        )

        with pytest.raises((PipeValidationError, ValidationError)) as exc_info:
            PipeFactory[PipeImgGen].make_from_blueprint(
                domain_code="test_domain",
                pipe_code="bad_pipe",
                blueprint=blueprint,
            )

        msg = str(exc_info.value)
        assert model in msg
        assert expected_in_message in msg.lower()

    def test_gemini_3_flash_with_16_9_at_2k_builds(
        self,
        load_empty_library: Callable[[], str],
    ) -> None:
        """Worked example: nano-banana-2 + landscape_16_9 + '2k' is valid and builds cleanly."""
        load_empty_library()
        _require_google_rules("nano-banana-2")

        blueprint = PipeImgGenBlueprint.model_validate(
            {
                "description": "Good config: nano-banana-2 + 16:9 @ 2k",
                "model": "nano-banana-2",
                "output": NativeConceptCode.IMAGE,
                "prompt": "A test prompt",
                "aspect_ratio": "landscape_16_9",
                "size": "2k",
            }
        )

        pipe = PipeFactory[PipeImgGen].make_from_blueprint(
            domain_code="test_domain",
            pipe_code="good_pipe_16_9_2k",
            blueprint=blueprint,
        )
        assert isinstance(pipe, PipeImgGen)

    def test_gemini_3_flash_with_exact_grid_hit_builds(
        self,
        load_empty_library: Callable[[], str],
    ) -> None:
        """Worked example: '2048x2048' exactly matches a Gemini 3 grid cell (1:1 @ 2K)."""
        load_empty_library()
        _require_google_rules("nano-banana-2")

        blueprint = PipeImgGenBlueprint.model_validate(
            {
                "description": "Good config: nano-banana-2 + exact grid hit",
                "model": "nano-banana-2",
                "output": NativeConceptCode.IMAGE,
                "prompt": "A test prompt",
                "size": "2048x2048",
            }
        )

        pipe = PipeFactory[PipeImgGen].make_from_blueprint(
            domain_code="test_domain",
            pipe_code="good_pipe_exact_grid_hit",
            blueprint=blueprint,
        )
        assert isinstance(pipe, PipeImgGen)
