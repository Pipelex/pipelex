"""The pattern routes the kit ships are each reachable: none sits behind an earlier, broader pattern.

An exact name is looked up before any pattern, but among patterns the first that matches wins, so a
narrow pattern declared below a broad one that covers it is dead, and silently so: its models go to
the broad pattern's backend.
"""

import tomllib

from pipelex.cogt.model_routing.routing_profile import RoutingProfile
from pipelex.cogt.model_routing.routing_profile_factory import RoutingProfileFactory, RoutingProfileLibraryBlueprint
from pipelex.kit.paths import get_kit_configs_dir
from pipelex.tools.misc.string_utils import matches_wildcard_pattern


def _kit_routing_profiles() -> list[RoutingProfile]:
    library_text = (get_kit_configs_dir() / "inference" / "routing_profiles.toml").read_text(encoding="utf-8")
    library_blueprint = RoutingProfileLibraryBlueprint.model_validate(tomllib.loads(library_text))
    return [
        RoutingProfileFactory.make_routing_profile(name=profile_name, blueprint=profile_blueprint)
        for profile_name, profile_blueprint in library_blueprint.profiles.items()
    ]


class TestRoutingProfileKitPatterns:
    def test_no_kit_pattern_route_is_shadowed_by_an_earlier_one(self) -> None:
        shadowed: list[str] = []
        for profile in _kit_routing_profiles():
            patterns = [(pattern, backend) for pattern, backend in profile.routes.items() if "*" in pattern]
            for later_index, (later_pattern, later_backend) in enumerate(patterns):
                # A name the later pattern matches, standing for all of them
                sample_model_name = later_pattern.replace("*", "x")
                for earlier_pattern, earlier_backend in patterns[:later_index]:
                    if earlier_backend != later_backend and matches_wildcard_pattern(sample_model_name, pattern=earlier_pattern):
                        shadowed.append(f"{profile.name}: '{later_pattern}' sits behind '{earlier_pattern}'")
        assert not shadowed, shadowed

    def test_the_pattern_example_routes_the_openai_only_models_to_openai(self) -> None:
        (profile,) = [profile for profile in _kit_routing_profiles() if profile.name == "example_routing_using_patterns"]
        for model_name in ("gpt-5.5-pro", "gpt-6.2-astra", "gpt-6.2-sol", "gpt-image-2.6-flare", "gpt-image-2.6-sunburst"):
            match = profile.get_backend_match_for_model(enabled_backends=["openai", "azure_openai", "openrouter"], model_name=model_name)
            assert match is not None
            assert match.backend_name == "openai", match
