# The img-gen taxonomy mapping modules are the neutral home the vendor img-gen factories moved into,
# and neutrality is the whole reason the move happened: their dispatch key is `AspectRatioTaxonomy`, a
# `cogt`-owned enum that names model families and no providers, and no family is served by a single
# adapter (the `openai` and `azure_openai` decks both ship GPT Image models; the gateway worker
# resolves Gemini geometry through the same mapping the native Google worker uses).
# Nothing else in the repo can catch a regression here: `pipelex.cogt` and
# `pipelex.providers` are BOTH kernel-layer, so the hub-layering guard and the import-closure test are
# blind to an edge between them by construction — see docs/contribute/hub-layering.md, "Known inversions".
#
# The coupling can come back by two routes. The direct one is a fresh `from openai import omit` in the
# module's own source (which is what the GPT mapping carried before the move); it is caught by
# `test_cogt_imports_no_vendor_sdk` in tests/unit/pipelex/cogt/test_cogt_dependency_boundaries.py, whose
# source walk covers every `pipelex/cogt/**` module, these mappings included, and pins its third-party
# surface. That pin is cogt-wide, not per module: a mapping importing a third-party root cogt already
# pins, such as `pydantic` or `httpx`, passes it, and that is deliberate, since neutrality here means no
# provider SDK and no adapter. The transitive route is an innocuous-looking `pipelex.cogt.*` import that
# drags an adapter in behind it, and the check below measures that import closure, scoped to
# `pipelex.providers`.

from __future__ import annotations

import subprocess  # ruff: ignore[suspicious-subprocess-import]
import sys
import textwrap
from pathlib import Path

#: Anchored on `tests/` by name rather than by a parent count — a depth index resolves silently to the
#: wrong directory when a module moves, and this repo has been bitten by exactly that.
_TESTS_ROOT = next(parent for parent in Path(__file__).resolve().parents if parent.name == "tests")
_MAPPING_DIR = _TESTS_ROOT.parent / "pipelex" / "cogt" / "img_gen"

#: Derived from disk rather than listed, so a third taxonomy family is covered the day it lands — within the
#: convention, and no further. The glob is non-recursive and suffix-keyed: it covers a new family only if
#: that family lands in this directory under the `img_gen_*_mapping.py` name. A mapping placed in a
#: subdirectory or named otherwise is simply not checked here. The convention is deliberately left unbound
#: by any test — this track's argument throughout was placement over indirection, and a naming rule enforced
#: by machinery is the shape it spent four review rounds deleting.
#:
#: A glob that stops matching is the failure mode that buys, and the test below guards it: it is not
#: parametrized, so its anti-vacuity assertion always runs.
MAPPING_MODULE_PATHS: list[Path] = sorted(_MAPPING_DIR.glob("img_gen_*_mapping.py"))

MAPPING_MODULE_QNAMES: list[str] = [f"pipelex.cogt.img_gen.{path.stem}" for path in MAPPING_MODULE_PATHS]

#: Wall-clock bound on the closure subprocess, so a deadlock presents as a failure rather than a hung suite.
SUBPROCESS_TIMEOUT_SECONDS = 300

_CLOSURE_SCRIPT = textwrap.dedent(
    """
    import importlib
    import sys

    for target in sys.argv[1:]:
        importlib.import_module(target)

    offenders = sorted(name for name in sys.modules if name.startswith("pipelex.providers"))
    if offenders:
        print(f"the img-gen mapping modules loaded {len(offenders)} provider adapter module(s): {offenders}")
        raise SystemExit(1)

    print("closure OK")
    """
)


class TestImgGenMappingNeutrality:
    def test_mapping_modules_load_no_provider_adapter(self) -> None:
        """Importing every mapping module in a fresh interpreter pulls in zero `pipelex.providers` modules."""
        # The module's anti-vacuity guard — see the note on MAPPING_MODULE_PATHS. The check would otherwise
        # measure nothing if the glob stopped matching.
        assert MAPPING_MODULE_QNAMES, f"no img_gen_*_mapping.py found under {_MAPPING_DIR} — this check measures nothing"

        try:
            result = subprocess.run(  # ruff: ignore[subprocess-without-shell-equals-true]
                [sys.executable, "-c", _CLOSURE_SCRIPT, *MAPPING_MODULE_QNAMES],
                capture_output=True,
                text=True,
                check=False,
                timeout=SUBPROCESS_TIMEOUT_SECONDS,
            )
        except subprocess.TimeoutExpired as exc:
            message = f"the closure subprocess did not finish within {SUBPROCESS_TIMEOUT_SECONDS}s"
            raise AssertionError(message) from exc

        assert result.returncode == 0, (
            "an img-gen mapping module reached a provider adapter. The dependency runs the other way: adapters "
            "import inward to these mappings, never the reverse. Neither the hub-layering guard nor the "
            "import-closure test can see this edge — both packages are kernel-layer.\n"
            f"stdout={result.stdout}\nstderr={result.stderr}"
        )
