"""The storage-scope module's read-scope helpers: validation, containment, and the segment-wise key check."""

import pytest

from pipelex.system.exceptions import RunParameterError
from pipelex.system.storage_scope import (
    is_key_within_read_scope,
    validate_read_scope,
    validate_storage_scope,
    validate_storage_scope_within_read_scope,
)


class TestReadScopeHelpers:
    def test_validate_read_scope_returns_a_valid_value(self) -> None:
        assert validate_read_scope(value="org_abc") == "org_abc"

    def test_an_unscoped_run_needs_no_containment(self) -> None:
        validate_storage_scope_within_read_scope(storage_scope="anything/at/all", read_scope=None)

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            ("org_abc/assets/x.png", True),
            ("org_abc/x.png", True),
            ("org_abc", False),
            ("org_abcdef/x.png", False),
            ("org_abc/../org_other/x.png", False),
            ("org_abc/./x.png", False),
            ("org_abc//x.png", False),
            ("org_abc\\x.png", False),
        ],
    )
    def test_is_key_within_read_scope_compares_by_segment(self, key: str, expected: bool) -> None:
        assert is_key_within_read_scope(key=key, read_scope="org_abc") is expected


class TestWorkspaceScopes:
    """A hosted run's storage scope carries a workspace, `<org>/<ws>/<mt>/<run>`, under a read scope `<org>/<ws>`.

    The storage scope gained a fourth segment; the read scope kept its bound of three, and the key check stays
    segment by segment, so a workspace never reads its sibling whose id merely starts with its own.
    """

    @pytest.mark.parametrize(
        "storage_scope",
        [
            pytest.param("org_acme/ws_1/mt_x/run_1", id="workspace-method-run"),
            pytest.param("org_acme/ws_1/runs/run_1", id="workspace-runs-run"),
        ],
    )
    def test_a_four_segment_storage_scope_is_accepted(self, storage_scope: str) -> None:
        assert validate_storage_scope(value=storage_scope) == storage_scope

    def test_a_five_segment_storage_scope_is_refused(self) -> None:
        with pytest.raises(RunParameterError, match="one to four path-safe segments"):
            validate_storage_scope(value="org_acme/ws_1/mt_x/run_1/extra")

    @pytest.mark.parametrize("read_scope", ["org_acme", "org_acme/ws_1", "org_acme/ws_1/mt_x"])
    def test_a_one_to_three_segment_read_scope_is_accepted(self, read_scope: str) -> None:
        assert validate_read_scope(value=read_scope) == read_scope

    def test_a_four_segment_read_scope_is_still_refused(self) -> None:
        with pytest.raises(RunParameterError, match="one to three path-safe segments"):
            validate_read_scope(value="org_acme/ws_1/mt_x/run_1")

    @pytest.mark.parametrize(
        "storage_scope",
        [
            pytest.param("org_acme/ws_1/mt_x/run_1", id="workspace-method-run"),
            pytest.param("org_acme/ws_1/runs/run_1", id="workspace-runs-run"),
        ],
    )
    def test_a_workspace_read_scope_contains_a_four_segment_storage_scope(self, storage_scope: str) -> None:
        validate_storage_scope_within_read_scope(storage_scope=storage_scope, read_scope="org_acme/ws_1")

    @pytest.mark.parametrize(
        "storage_scope",
        [
            pytest.param("org_acme/ws_2/mt_x/run_1", id="sibling-workspace"),
            pytest.param("org_acme/ws_1x/mt_x/run_1", id="workspace-sharing-a-string-prefix"),
            pytest.param("org_other/ws_1/mt_x/run_1", id="other-organization"),
        ],
    )
    def test_a_storage_scope_outside_the_workspace_is_refused(self, storage_scope: str) -> None:
        with pytest.raises(RunParameterError):
            validate_storage_scope_within_read_scope(storage_scope=storage_scope, read_scope="org_acme/ws_1")

    @pytest.mark.parametrize(
        ("key", "expected"),
        [
            pytest.param("org_acme/ws_1/uploads/x.png", True, id="workspace-upload"),
            pytest.param("org_acme/ws_1/mt_x/run_0/generated/abc/value.txt", True, id="earlier-run-output"),
            pytest.param("org_acme/ws_1/runs/run_0/assets/abc/value.json", True, id="earlier-runs-run-asset"),
            pytest.param("org_acme/ws_2/uploads/x.png", False, id="sibling-workspace"),
            pytest.param("org_acme/ws_1x/uploads/x.png", False, id="workspace-sharing-a-string-prefix"),
            pytest.param("org_acme/uploads/x.png", False, id="organization-level-key"),
            pytest.param("org_acme/ws_1", False, id="the-scope-itself"),
            pytest.param("org_other/ws_1/uploads/x.png", False, id="other-organization"),
            pytest.param("org_acme/ws_1/../ws_2/x.png", False, id="traversal-to-sibling"),
        ],
    )
    def test_is_key_within_a_workspace_read_scope_compares_by_segment(self, key: str, expected: bool) -> None:
        assert is_key_within_read_scope(key=key, read_scope="org_acme/ws_1") is expected
