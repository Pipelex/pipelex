"""Boot tolerance — a stale configuration warns instead of stopping the world.

The failure this is about is ordinary and unpleasant: a schema change lands, the file on the
machine is the old shape, and the next boot dies on `extra="forbid"` with a pydantic error naming
a key the user never chose to have. Tolerance replays the surface's ledger over the same files
**in memory**, validates what comes back, and boots with a warning if that succeeds.

Two properties carry the whole design, and most of the tests below exist to hold one of them:

- **Boot tolerates only what the ledger explains.** Anything else raises exactly what it raised
  before. The retry either recovers or gets out of the way — it never softens an error.
- **Boot never writes.** Only the explicit `migrate` command does. A tolerated boot leaves the
  file exactly as it found it, backups included, which is why the same warning keeps appearing
  until the user runs the command.

The stale documents here are **real**: `telemetry-config@2` is the entry the package ships and
`goldens/telemetry-config/before@2.toml` is the flat document it exists to carry forward, read
live rather than copied. The tests on the other surfaces plant a synthetic ledger in a temporary
migration directory instead: what is under test there is the wiring — which loader retries, over
which files, and what it warns — and a synthetic ledger holds that still while the shipped ledgers
go on gaining entries underneath it.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import TYPE_CHECKING

import pytest

from pipelex import log
from pipelex.migration.goldens import pre_history_document_path
from pipelex.migration.ledger import packaged_migration_dir
from pipelex.system.configuration import config_surface as config_surface_module
from pipelex.system.configuration.config_loader import ConfigLoader
from pipelex.system.configuration.config_surface import (
    PIPELEX_CONFIG_SURFACE_ID,
    TELEMETRY_CONFIG_SURFACE_ID,
    StaleConfigurationFile,
    StaleConfigurationWarning,
    replay_surface_files_in_memory,
    stale_configuration_warning,
)
from pipelex.system.configuration.configs import PipelexConfig
from pipelex.system.exceptions import ConfigValidationError
from pipelex.system.telemetry import telemetry_loader as telemetry_loader_module
from pipelex.system.telemetry.exceptions import TelemetryConfigValidationError
from pipelex.system.telemetry.telemetry_config import PostHogMode, TelemetryConfig
from pipelex.system.telemetry.telemetry_loader import load_telemetry_config
from pipelex.tools.log.log_dispatch import LogDispatch
from pipelex.tools.log.log_fields import USER_ACTION_FIELD
from pipelex.tools.log.log_levels import LogLevel
from pipelex.tools.secrets.env_secrets_provider import EnvSecretsProvider

if TYPE_CHECKING:
    from pytest_mock import MockerFixture

    from pipelex.migration.plan import MigrationPlan


pytestmark = pytest.mark.usefixtures("no_pipelex_home", "every_folder_trusted")


def old_shape_telemetry_document() -> str:
    """The flat pre-`[custom_posthog]` document the shipped entry is about, read from the package."""
    path = pre_history_document_path(migration_dir=packaged_migration_dir(), surface_id=TELEMETRY_CONFIG_SURFACE_ID, schema_version=2)
    return path.read_text(encoding="utf-8")


def write_synthetic_ledger(
    *,
    migration_dir: Path,
    surface_id: str,
    base_file: str,
    ops_body: str,
    min_supported_schema_version: int = 0,
    subdirectory: str = "",
) -> None:
    """A one-entry ledger for a surface whose real ledger has nothing in it yet."""
    ledgers_dir = migration_dir / "ledgers"
    ledgers_dir.mkdir(parents=True, exist_ok=True)
    (ledgers_dir / f"{surface_id}.toml").write_text(
        f"""
[surface]
id = "{surface_id}"
title = "A surface under test"
base_file = "{base_file}"
subdirectory = "{subdirectory}"
current_schema_version = 2
min_supported_schema_version = {min_supported_schema_version}

[[migration]]
id = "{surface_id}@2"
to_schema_version = 2
introduced_in = "0.46.0"
breaking = true
safety = "safe"
title = "Give the setting its current name"
description = "The setting was renamed and this entry carries a file written before that onto the current shape."

{ops_body}
""",
        encoding="utf-8",
    )


@pytest.fixture
def fake_dirs(tmp_path: Path, mocker: MockerFixture) -> tuple[Path, Path]:
    """A fake home and project tree, so a loader reads test files rather than the machine's own."""
    fake_home = tmp_path / "home"
    global_dir = fake_home / ".pipelex"
    global_dir.mkdir(parents=True)

    project_root = tmp_path / "project"
    (project_root / ".git").mkdir(parents=True)
    project_dir = project_root / ".pipelex"
    project_dir.mkdir()

    mocker.patch.object(Path, "home", return_value=fake_home)
    mocker.patch.object(Path, "cwd", return_value=project_root)

    return global_dir, project_dir


@pytest.fixture
def secrets_provider() -> EnvSecretsProvider:
    return EnvSecretsProvider()


@pytest.fixture
def synthetic_migration_dir(tmp_path: Path, mocker: MockerFixture) -> Path:
    """Point the boot-tolerance helper at a migration directory this test owns."""
    migration_dir = tmp_path / "migration"
    mocker.patch.object(config_surface_module, "packaged_migration_dir", return_value=migration_dir)
    return migration_dir


class TestReplayingASurfaceInMemory:
    """The shared helper, against the ledger and the old-shape document the package ships."""

    def test_a_current_file_is_nothing_the_ledger_has_to_say_about(self, tmp_path: Path) -> None:
        """`None` is the answer that keeps a healthy machine out of every branch below."""
        current = tmp_path / "telemetry.toml"
        current.write_text('[custom_posthog]\nmode = "off"\n', encoding="utf-8")

        assert replay_surface_files_in_memory(surface_id=TELEMETRY_CONFIG_SURFACE_ID, paths=[current]) is None

    def test_an_old_shape_file_comes_back_carried_forward(self, tmp_path: Path) -> None:
        stale = tmp_path / "telemetry.toml"
        stale.write_text(old_shape_telemetry_document(), encoding="utf-8")

        replayed = replay_surface_files_in_memory(surface_id=TELEMETRY_CONFIG_SURFACE_ID, paths=[stale])

        assert replayed is not None
        assert "telemetry_mode" not in replayed.config_dict, "the flat key is what the entry moves away"
        assert TelemetryConfig.model_validate(replayed.config_dict).custom_posthog is not None
        assert [step.entry_id for step in replayed.plans[0].steps] == ["telemetry-config@2"]

    def test_the_file_on_disk_is_not_touched(self, tmp_path: Path) -> None:
        """Boot never writes. Only `pipelex migrate` does, which is why the warning keeps coming back."""
        stale = tmp_path / "telemetry.toml"
        stale.write_text(old_shape_telemetry_document(), encoding="utf-8")
        before = stale.read_bytes()

        replay_surface_files_in_memory(surface_id=TELEMETRY_CONFIG_SURFACE_ID, paths=[stale])

        assert stale.read_bytes() == before
        assert list(tmp_path.iterdir()) == [stale], "a boot leaves no backup beside the file either"

    def test_a_missing_file_is_skipped_and_the_files_beside_it_still_merge(self, tmp_path: Path) -> None:
        """Every layer of a surface is optional, exactly as it is on the ordinary load path."""
        stale = tmp_path / "telemetry.toml"
        stale.write_text(old_shape_telemetry_document(), encoding="utf-8")

        replayed = replay_surface_files_in_memory(
            surface_id=TELEMETRY_CONFIG_SURFACE_ID,
            paths=[tmp_path / "telemetry_override.toml", stale, tmp_path / "telemetry_local.toml"],
        )

        assert replayed is not None
        assert len(replayed.plans) == 1, "a file that is not there is not a file the report is about"

    def test_a_later_layer_wins_on_a_key_both_carry(self, tmp_path: Path) -> None:
        """The merge order is the loader's, so the tolerated configuration is the same one."""
        base = tmp_path / "telemetry.toml"
        base.write_text('telemetry_mode = "off"\n', encoding="utf-8")
        override = tmp_path / "telemetry_override.toml"
        override.write_text('telemetry_mode = "anonymous"\n', encoding="utf-8")

        replayed = replay_surface_files_in_memory(surface_id=TELEMETRY_CONFIG_SURFACE_ID, paths=[base, override])

        assert replayed is not None
        assert replayed.config_dict["custom_posthog"]["mode"] == PostHogMode.ANONYMOUS

    def test_a_file_that_cannot_be_parsed_abandons_the_whole_retry(self, tmp_path: Path) -> None:
        """Skipping it would drop a layer, and a retry that then validated would boot on a
        configuration the user does not have. The file's own parse error is the one to show.
        """
        stale = tmp_path / "telemetry.toml"
        stale.write_text(old_shape_telemetry_document(), encoding="utf-8")
        broken = tmp_path / "telemetry_override.toml"
        broken.write_text("this is not = = toml\n", encoding="utf-8")

        assert replay_surface_files_in_memory(surface_id=TELEMETRY_CONFIG_SURFACE_ID, paths=[stale, broken]) is None

    def test_the_reserved_meta_table_is_stripped(self, tmp_path: Path) -> None:
        """The helper replaces the loader's read-and-merge, so it owes the strip that came with it."""
        stale = tmp_path / "telemetry.toml"
        # Root keys before the table header, because a header absorbs every scalar that follows it.
        stale.write_text('telemetry_mode = "off"\n\n[meta]\nschema_version = 1\n', encoding="utf-8")

        replayed = replay_surface_files_in_memory(surface_id=TELEMETRY_CONFIG_SURFACE_ID, paths=[stale])

        assert replayed is not None
        assert "meta" not in replayed.config_dict


class TestTheRetryHonoursTheSchemaVersionFloor:
    """A file older than the ledger reaches is refused by `pipelex migrate`; the retry must not boot it.

    The applier skips an absent target and reports success, so a ledger whose oldest entries were
    squashed away would carry such a file "forward" while leaving it under-migrated — and the boot
    would then tell the user to run a command that declines the same file. The retry gets out of
    the way instead, and the error path's scan reports the floor for what it is.
    """

    OPS = (
        '[[migration.ops]]\nkind = "rename_table_key"\ntable_path = ["runtime", "log"]\n'
        'key = "old_default_log_level"\nnew_key = "default_log_level"\n'
    )

    def _stale_file(self, *, directory: Path, declared: int) -> Path:
        stale = directory / "pipelex.toml"
        stale.write_text(f'[meta]\nschema_version = {declared}\n\n[runtime.log]\nold_default_log_level = "DEBUG"\n', encoding="utf-8")
        return stale

    def test_a_file_declaring_a_version_below_the_floor_declines_the_retry(self, tmp_path: Path, synthetic_migration_dir: Path) -> None:
        write_synthetic_ledger(
            migration_dir=synthetic_migration_dir,
            surface_id=PIPELEX_CONFIG_SURFACE_ID,
            base_file="pipelex.toml",
            ops_body=self.OPS,
            min_supported_schema_version=2,
        )
        stale = self._stale_file(directory=tmp_path, declared=1)

        assert replay_surface_files_in_memory(surface_id=PIPELEX_CONFIG_SURFACE_ID, paths=[stale]) is None

    def test_a_file_declaring_the_floor_itself_is_still_carried_forward(self, tmp_path: Path, synthetic_migration_dir: Path) -> None:
        """The floor is the oldest version the ledger still reaches, not the first one it refuses."""
        write_synthetic_ledger(
            migration_dir=synthetic_migration_dir,
            surface_id=PIPELEX_CONFIG_SURFACE_ID,
            base_file="pipelex.toml",
            ops_body=self.OPS,
            min_supported_schema_version=2,
        )
        stale = self._stale_file(directory=tmp_path, declared=2)

        replayed = replay_surface_files_in_memory(surface_id=PIPELEX_CONFIG_SURFACE_ID, paths=[stale])

        assert replayed is not None
        assert replayed.config_dict["runtime"]["log"]["default_log_level"] == "DEBUG"

    def test_the_loader_then_raises_the_users_own_error(self, fake_dirs: tuple[Path, Path], synthetic_migration_dir: Path) -> None:
        """Which names the stale key — and whose `migration` block is where the floor gets reported."""
        global_dir, _ = fake_dirs
        write_synthetic_ledger(
            migration_dir=synthetic_migration_dir,
            surface_id=PIPELEX_CONFIG_SURFACE_ID,
            base_file="pipelex.toml",
            ops_body=self.OPS,
            min_supported_schema_version=2,
        )
        self._stale_file(directory=global_dir, declared=1)

        with pytest.raises(ConfigValidationError, match="old_default_log_level"):
            ConfigLoader().load_config_validated(config_cls=PipelexConfig)


class TestWhatTheWarningSays:
    RENAME_OPS = (
        '[[migration.ops]]\nkind = "rename_table_key"\ntable_path = ["runtime", "log"]\n'
        'key = "old_default_log_level"\nnew_key = "default_log_level"\n'
    )
    STALE_BODY = '[runtime.log]\nold_default_log_level = "DEBUG"\n'

    @staticmethod
    def _stale_telemetry_plans(*, directory: Path, body: str | None = None) -> tuple[Path, list[MigrationPlan]]:
        stale = directory / "telemetry.toml"
        stale.write_text(body if body is not None else old_shape_telemetry_document(), encoding="utf-8")
        replayed = replay_surface_files_in_memory(surface_id=TELEMETRY_CONFIG_SURFACE_ID, paths=[stale])
        assert replayed is not None
        return stale, replayed.plans

    def test_it_names_the_file_and_the_remedy(self, tmp_path: Path) -> None:
        stale, plans = self._stale_telemetry_plans(directory=tmp_path)

        warning = stale_configuration_warning(plans=plans, walked_dirs=[tmp_path])

        assert [stale_file.file_path for stale_file in warning.files] == [stale]
        assert warning.files[0].is_reached_by_migrate

    def test_each_stale_file_is_a_line_of_its_own_with_a_fixed_message(self, tmp_path: Path, mocker: MockerFixture) -> None:
        """The shape the log-call conventions give it: the message names the remedy, the file rides a field.

        One line per file rather than one listing them all, because a field the console cuts at
        its width cannot carry a list of paths a person has to read, and the message cannot carry
        them without becoming a different string on every boot. The two files sit on either side
        of the walk, so the two lines name the two remedies, and neither message mentions a path.
        """
        walked = tmp_path / "walked"
        walked.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        inside_file, inside_plans = self._stale_telemetry_plans(directory=walked)
        outside_file, outside_plans = self._stale_telemetry_plans(directory=outside)
        warning_spy = mocker.patch.object(log, "warning")

        stale_configuration_warning(plans=inside_plans + outside_plans, walked_dirs=[walked]).emit()

        assert warning_spy.call_count == 2
        inside_call, outside_call = warning_spy.call_args_list
        assert inside_call.args[0] == outside_call.args[0] == "A configuration file is out of date and was migrated in memory only"
        assert inside_call.kwargs["fields"] == {
            "file.path": str(inside_file),
            "migration_steps": ["Nest the flat telemetry settings under [custom_posthog]"],
            "has_blocked_steps": False,
            USER_ACTION_FIELD: "Run pipelex migrate to update it",
        }
        assert outside_call.kwargs["fields"][USER_ACTION_FIELD] == "Update it where it lives, since pipelex migrate does not reach it"
        assert outside_call.kwargs["fields"]["file.path"] == str(outside_file)
        for call in (inside_call, outside_call):
            assert str(tmp_path) not in call.args[0]

    @pytest.mark.parametrize(
        ("topic", "is_reached_by_migrate", "has_blocked_steps", "expected_remedy"),
        [
            ("in reach", True, False, "Run pipelex migrate to update it"),
            ("in reach, blocked", True, True, "Run pipelex migrate to update it, and make by hand the changes it reports it cannot apply"),
            ("out of reach", False, False, "Update it where it lives, since pipelex migrate does not reach it"),
            (
                "out of reach, blocked",
                False,
                True,
                "Update it where it lives, with the changes no migration can apply, since pipelex migrate does not reach it",
            ),
        ],
    )
    def test_every_file_is_one_event_and_its_advice_says_its_remedy(
        self, tmp_path: Path, mocker: MockerFixture, topic: str, is_reached_by_migrate: bool, has_blocked_steps: bool, expected_remedy: str
    ) -> None:
        """Whatever its remedy, a stale file is one event, so a log store counts it under one message: the message says the file
        was migrated in memory only, and the remedy, `pipelex migrate` or an edit where the file lives, is its advice.
        """
        stale_file = StaleConfigurationFile(
            file_path=tmp_path / "pipelex.toml",
            is_reached_by_migrate=is_reached_by_migrate,
            migration_steps=["Rename the default log level"],
            has_blocked_steps=has_blocked_steps,
        )
        warning_spy = mocker.patch.object(log, "warning")

        StaleConfigurationWarning(files=[stale_file]).emit()

        warning_spy.assert_called_once()
        assert warning_spy.call_args.args[0] == "A configuration file is out of date and was migrated in memory only", topic
        assert warning_spy.call_args.kwargs["fields"][USER_ACTION_FIELD] == expected_remedy, topic
        assert stale_file.user_action == expected_remedy, f"{topic}: a host that prints the warning itself reads the same remedy"
        assert warning_spy.call_args.kwargs["fields"]["has_blocked_steps"] is has_blocked_steps

    def test_it_says_what_the_ledger_carried_and_nothing_read_from_the_file(self, tmp_path: Path) -> None:
        """Ledger text only, the same rule the migration report obeys — a boot warning is read in
        the same places a report is, and a user's own values have no business in either.
        """
        _, plans = self._stale_telemetry_plans(directory=tmp_path, body='telemetry_mode = "off"\nproject_api_key = "phc_a_secret_the_user_owns"\n')

        warning = stale_configuration_warning(plans=plans, walked_dirs=[tmp_path])

        assert warning.files[0].migration_steps == ["Nest the flat telemetry settings under [custom_posthog]"]
        assert "phc_a_secret_the_user_owns" not in repr(warning.files[0].log_fields())

    def test_a_file_outside_the_walk_is_not_offered_the_command(self, tmp_path: Path) -> None:
        """`Pipelex.make(config_dir=…)` outside the two walked directories is the live case.

        Boot tolerance replays whatever the loader merged, so it reaches such a file; `pipelex
        migrate`'s walk is fixed and never will. Naming the command there would promise, on every
        boot, a remedy that then reports nothing to do — the same rule the migration report obeys:
        a remedy is named only where it would write.
        """
        embedder_dir = tmp_path / "embedder"
        embedder_dir.mkdir()
        stale, plans = self._stale_telemetry_plans(directory=embedder_dir)

        warning = stale_configuration_warning(plans=plans, walked_dirs=[tmp_path / "global", tmp_path / "project"])

        assert [stale_file.file_path for stale_file in warning.files] == [stale]
        assert not warning.files[0].is_reached_by_migrate

    def test_a_walk_of_one_file_in_and_one_out_names_each_side(self, tmp_path: Path) -> None:
        """The mixed case is reachable, and a single remedy would be wrong for one of them.

        A load merges tiers from several directories at once — under unit testing it also merges
        this repository's own `tests/pipelex_unit_test.toml`, which is outside the walk by design.
        So each file carries its own reach rather than the load picking one remedy for all of them.
        """
        walked = tmp_path / "walked"
        walked.mkdir()
        outside = tmp_path / "outside"
        outside.mkdir()
        inside_file, inside_plans = self._stale_telemetry_plans(directory=walked)
        outside_file, outside_plans = self._stale_telemetry_plans(directory=outside)

        warning = stale_configuration_warning(plans=inside_plans + outside_plans, walked_dirs=[walked])

        assert [(stale_file.file_path, stale_file.is_reached_by_migrate) for stale_file in warning.files] == [
            (inside_file, True),
            (outside_file, False),
        ]

    def test_a_file_in_a_directory_its_own_surface_does_not_own_is_out_of_reach(self, tmp_path: Path) -> None:
        """The walk reaches `inference/backends/` now — but for the surface that owns it, not for any file in it.

        A `telemetry.toml` sitting there is out of reach exactly as it was when the walk stopped at
        the top level, because the telemetry surface's own directory is the configuration directory
        itself. Reach is per surface, not per path.
        """
        nested = tmp_path / "inference" / "backends"
        nested.mkdir(parents=True)
        _, plans = self._stale_telemetry_plans(directory=nested)

        warning = stale_configuration_warning(plans=plans, walked_dirs=[tmp_path])

        assert not warning.files[0].is_reached_by_migrate

    def test_a_file_in_the_directory_its_surface_owns_is_in_reach(self, tmp_path: Path, synthetic_migration_dir: Path) -> None:
        """The other half, and the one the fourth surface needs: reach follows the surface's own directory.

        The ledger is synthetic because the reach is read from the ledger rather than from the
        surface registry — this module's own layering rule — so the ledger *is* what is under test
        here, and a synthetic one exercises it without waiting on a real surface to own a
        subdirectory.
        """
        write_synthetic_ledger(
            migration_dir=synthetic_migration_dir,
            surface_id=PIPELEX_CONFIG_SURFACE_ID,
            base_file="pipelex.toml",
            subdirectory="inference/backends",
            ops_body=self.RENAME_OPS,
        )
        owned = tmp_path / "inference" / "backends"
        owned.mkdir(parents=True)
        stale = owned / "pipelex.toml"
        stale.write_text(self.STALE_BODY, encoding="utf-8")
        replayed = replay_surface_files_in_memory(surface_id=PIPELEX_CONFIG_SURFACE_ID, paths=[stale])
        assert replayed is not None

        warning = stale_configuration_warning(plans=replayed.plans, walked_dirs=[tmp_path])

        assert warning.files[0].is_reached_by_migrate

    def test_a_directory_no_surface_owns_stays_out_of_reach(self, tmp_path: Path, synthetic_migration_dir: Path) -> None:
        """`inference/deck/` is beside a directory the walk now enters and is still never entered itself.

        The pair with the test above is the point: the same surface, the same configuration
        directory, one directory deeper on either side of the claim — and only the one the ledger
        names is offered the command.
        """
        write_synthetic_ledger(
            migration_dir=synthetic_migration_dir,
            surface_id=PIPELEX_CONFIG_SURFACE_ID,
            base_file="pipelex.toml",
            subdirectory="inference/backends",
            ops_body=self.RENAME_OPS,
        )
        unowned = tmp_path / "inference" / "deck"
        unowned.mkdir(parents=True)
        stale = unowned / "pipelex.toml"
        stale.write_text(self.STALE_BODY, encoding="utf-8")
        replayed = replay_surface_files_in_memory(surface_id=PIPELEX_CONFIG_SURFACE_ID, paths=[stale])
        assert replayed is not None

        warning = stale_configuration_warning(plans=replayed.plans, walked_dirs=[tmp_path])

        assert not warning.files[0].is_reached_by_migrate

    def test_a_file_symlinked_out_of_a_walked_directory_is_still_in_reach(self, tmp_path: Path) -> None:
        """Where the file points is not where the command looks for it.

        A `telemetry.toml` symlinked out to a dotfiles repository — chezmoi, stow and yadm all do
        this — is enumerated by the walk's `iterdir` like any other entry and written straight
        through, so the remedy applies to it. Resolving the file rather than its directory would
        move its parent outside the walk and tell the user to go and edit it by hand, which is both
        wrong and the advice most likely to be followed, since the target really is somewhere else.
        """
        walked = tmp_path / "walked"
        walked.mkdir()
        elsewhere = tmp_path / "dotfiles"
        elsewhere.mkdir()
        target, _ = self._stale_telemetry_plans(directory=elsewhere)
        link = walked / "telemetry.toml"
        link.symlink_to(target)

        replayed = replay_surface_files_in_memory(surface_id=TELEMETRY_CONFIG_SURFACE_ID, paths=[link])
        assert replayed is not None
        warning = stale_configuration_warning(plans=replayed.plans, walked_dirs=[walked])

        assert warning.files[0].is_reached_by_migrate


class TestTheTelemetryLoader:
    """The one surface whose shipped ledger already carries a real entry."""

    def test_an_old_shape_file_boots_with_a_warning(
        self,
        fake_dirs: tuple[Path, Path],
        secrets_provider: EnvSecretsProvider,
        mocker: MockerFixture,
    ) -> None:
        global_dir, _ = fake_dirs
        stale = global_dir / "telemetry.toml"
        stale.write_text(old_shape_telemetry_document(), encoding="utf-8")
        before = stale.read_bytes()
        warning = mocker.patch.object(log, "warning")

        config = load_telemetry_config(secrets_provider=secrets_provider)

        assert config.custom_posthog is not None
        assert stale.read_bytes() == before, "a tolerated boot writes nothing"
        assert "pipelex migrate" in warning.call_args.kwargs["fields"][USER_ACTION_FIELD]
        assert warning.call_args.kwargs["fields"]["file.path"] == str(stale)

    def test_a_file_the_ledger_cannot_explain_still_raises(
        self,
        fake_dirs: tuple[Path, Path],
        secrets_provider: EnvSecretsProvider,
    ) -> None:
        """Tolerance widens what starts; it never widens what is silently accepted."""
        global_dir, _ = fake_dirs
        (global_dir / "telemetry.toml").write_text("not_a_telemetry_setting = true\n", encoding="utf-8")

        with pytest.raises(TelemetryConfigValidationError):
            load_telemetry_config(secrets_provider=secrets_provider)

    def test_a_file_the_ledger_only_half_explains_raises_the_original_error(
        self,
        fake_dirs: tuple[Path, Path],
        secrets_provider: EnvSecretsProvider,
    ) -> None:
        """The branch where the retry does real work and still does not get there.

        This file is flat *and* carries a key no telemetry schema ever had, so the replay applies
        — the entry's operations fire — and the re-validation fails anyway. Tolerance widens what
        starts, never what is accepted, so what the user sees is the error their file produces.
        """
        global_dir, _ = fake_dirs
        (global_dir / "telemetry.toml").write_text('telemetry_mode = "off"\nnot_a_telemetry_setting = true\n', encoding="utf-8")

        with pytest.raises(TelemetryConfigValidationError, match="not_a_telemetry_setting"):
            load_telemetry_config(secrets_provider=secrets_provider)

    def test_an_old_shape_tier_file_is_carried_forward_too(
        self,
        fake_dirs: tuple[Path, Path],
        secrets_provider: EnvSecretsProvider,
    ) -> None:
        """The retry covers every layer the loader merged, not only the base file."""
        global_dir, project_dir = fake_dirs
        (global_dir / "telemetry.toml").write_text('[custom_posthog]\nmode = "off"\n', encoding="utf-8")
        (project_dir / "telemetry_override.toml").write_text('telemetry_mode = "anonymous"\n', encoding="utf-8")

        config = load_telemetry_config(secrets_provider=secrets_provider)

        assert config.custom_posthog is not None
        assert config.custom_posthog.mode is PostHogMode.ANONYMOUS

    @pytest.mark.usefixtures("fake_dirs")
    def test_a_healthy_configuration_never_reaches_the_ledger(
        self,
        secrets_provider: EnvSecretsProvider,
        mocker: MockerFixture,
    ) -> None:
        """The replay runs on the failure path only, so a current machine pays nothing for it."""
        retry = mocker.spy(telemetry_loader_module, "replay_surface_files_in_memory")

        load_telemetry_config(secrets_provider=secrets_provider)

        assert retry.call_count == 0


class TestTheMainConfigurationLoader:
    def test_an_old_shape_file_is_validated_after_the_replay(
        self,
        fake_dirs: tuple[Path, Path],
        synthetic_migration_dir: Path,
        mocker: MockerFixture,
    ) -> None:
        """And the *migrated* value is the one that lands, not merely a configuration that parses.

        The main configuration is what *configures logging*, so at this point in a boot no handler
        is installed yet: the warning is parked on the loader for the boot to emit once one is. The
        unconfigured dispatch here is a cold boot's, whose lines go to the stdlib's default handling.
        """
        global_dir, _ = fake_dirs
        write_synthetic_ledger(
            migration_dir=synthetic_migration_dir,
            surface_id=PIPELEX_CONFIG_SURFACE_ID,
            base_file="pipelex.toml",
            ops_body='[[migration.ops]]\nkind = "rename_table_key"\ntable_path = ["runtime", "log"]\n'
            'key = "old_default_log_level"\nnew_key = "default_log_level"\n',
        )
        (global_dir / "pipelex.toml").write_text('[runtime.log]\nold_default_log_level = "DEBUG"\n', encoding="utf-8")
        mocker.patch.object(log, "log_dispatch", LogDispatch())
        loader = ConfigLoader()

        config = loader.load_config_validated(config_cls=PipelexConfig)

        assert config.runtime.log.default_log_level is LogLevel.DEBUG
        parked = loader.take_stale_configuration_warning()
        assert parked is not None
        assert [stale_file.is_reached_by_migrate for stale_file in parked.files] == [True]
        assert loader.take_stale_configuration_warning() is None, "a warning is emitted once"

    def test_the_warning_reads_the_walk_off_the_loader_rather_than_deriving_its_own(
        self,
        fake_dirs: tuple[Path, Path],
        synthetic_migration_dir: Path,
        mocker: MockerFixture,
    ) -> None:
        """The other end of the one derivation `pipelex migrate`'s walk also reads.

        Patched to walk nothing, the loader must decline to name the command for the very file it
        just carried forward. A second derivation living here would keep naming it — and that is
        precisely the disagreement the shared property exists to make impossible, in the direction
        that matters, since a boot promising a remedy the command declines is the one a user acts
        on.
        """
        global_dir, _ = fake_dirs
        write_synthetic_ledger(
            migration_dir=synthetic_migration_dir,
            surface_id=PIPELEX_CONFIG_SURFACE_ID,
            base_file="pipelex.toml",
            ops_body='[[migration.ops]]\nkind = "rename_table_key"\ntable_path = ["runtime", "log"]\n'
            'key = "old_default_log_level"\nnew_key = "default_log_level"\n',
        )
        (global_dir / "pipelex.toml").write_text('[runtime.log]\nold_default_log_level = "DEBUG"\n', encoding="utf-8")
        mocker.patch.object(log, "log_dispatch", LogDispatch())
        mocker.patch.object(ConfigLoader, "existing_config_dirs", new_callable=mocker.PropertyMock, return_value=[])
        loader = ConfigLoader()

        loader.load_config_validated(config_cls=PipelexConfig)

        parked = loader.take_stale_configuration_warning()
        assert parked is not None
        assert [stale_file.is_reached_by_migrate for stale_file in parked.files] == [False]

    def test_a_load_that_recovers_logs_nothing_of_the_refusal_it_recovered_from(
        self,
        fake_dirs: tuple[Path, Path],
        synthetic_migration_dir: Path,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """The first validation refuses the stale file before the replay carries it forward, and that refusal is the loader's to
        handle: a load that recovers says only what the parked warning says, never a traceback of the error it got past.
        """
        global_dir, _ = fake_dirs
        write_synthetic_ledger(
            migration_dir=synthetic_migration_dir,
            surface_id=PIPELEX_CONFIG_SURFACE_ID,
            base_file="pipelex.toml",
            ops_body='[[migration.ops]]\nkind = "rename_table_key"\ntable_path = ["runtime", "log"]\n'
            'key = "old_default_log_level"\nnew_key = "default_log_level"\n',
        )
        (global_dir / "pipelex.toml").write_text('[runtime.log]\nold_default_log_level = "DEBUG"\n', encoding="utf-8")
        loader = ConfigLoader()

        with caplog.at_level(logging.DEBUG):
            loader.load_config_validated(config_cls=PipelexConfig)

        assert loader.take_stale_configuration_warning() is not None, "the load did recover"
        assert [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING or record.exc_info] == []

    @pytest.mark.usefixtures("fake_dirs")
    def test_a_healthy_configuration_parks_no_warning(self) -> None:
        loader = ConfigLoader()

        loader.load_config_validated(config_cls=PipelexConfig)

        assert loader.take_stale_configuration_warning() is None

    def test_programmatic_overrides_are_re_applied_over_the_replay(
        self,
        fake_dirs: tuple[Path, Path],
        synthetic_migration_dir: Path,
    ) -> None:
        """They are a layer of the load rather than a property of the files, and the replay only
        ever sees the files — so a retry that forgot them would boot a different configuration.
        """
        global_dir, _ = fake_dirs
        write_synthetic_ledger(
            migration_dir=synthetic_migration_dir,
            surface_id=PIPELEX_CONFIG_SURFACE_ID,
            base_file="pipelex.toml",
            ops_body='[[migration.ops]]\nkind = "rename_table_key"\ntable_path = ["runtime", "log"]\n'
            'key = "old_default_log_level"\nnew_key = "default_log_level"\n',
        )
        (global_dir / "pipelex.toml").write_text('[runtime.log]\nold_default_log_level = "DEBUG"\n', encoding="utf-8")

        config = ConfigLoader().load_config_validated(
            config_cls=PipelexConfig,
            extra_overrides={"runtime": {"log": {"default_log_level": "WARNING"}}},
        )

        assert config.runtime.log.default_log_level is LogLevel.WARNING

    @pytest.mark.usefixtures("fake_dirs", "synthetic_migration_dir")
    def test_a_configuration_the_ledger_cannot_explain_still_raises_the_users_own_error(self, caplog: pytest.LogCaptureFixture) -> None:
        """And the message still names the key, which is the only thing that tells them what to fix.

        The migration directory here holds no ledger at all, so the retry cannot even be attempted
        — the case that proves a failure *inside* the retry never replaces the failure outside it.
        Raising it logs nothing: the error is reported where it is handled, once.
        """
        with caplog.at_level(logging.DEBUG), pytest.raises(ConfigValidationError, match="not_a_real_setting"):
            ConfigLoader().load_config_validated(
                config_cls=PipelexConfig,
                extra_overrides={"not_a_real_setting": True},
            )

        assert [record.getMessage() for record in caplog.records if record.levelno >= logging.WARNING or record.exc_info] == []

    @pytest.mark.usefixtures("fake_dirs")
    def test_a_healthy_configuration_never_reaches_the_ledger(self, mocker: MockerFixture) -> None:
        retry = mocker.spy(ConfigLoader, "_config_the_ledger_can_explain")

        ConfigLoader().load_config_validated(config_cls=PipelexConfig)

        assert retry.call_count == 0
