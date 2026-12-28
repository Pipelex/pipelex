"""Declares the server's folder trusted before anything imports pipelex.

pipelex decides whether to load the working directory's `.env` while it is first imported, and reads `.pipelex/` only in
a trusted folder. Whoever runs these tests already runs this checkout's code, so its own configuration applies to them.
It is a file of its own because `tests/conftest.py` imports pipelex, and pytest loads this one first.
"""

import os
from pathlib import Path

_TRUSTED_FOLDERS_ENV_KEY = "PIPELEX_TRUSTED_FOLDERS"

os.environ[_TRUSTED_FOLDERS_ENV_KEY] = os.pathsep.join(
    [str(Path(__file__).resolve().parent), *filter(None, [os.environ.get(_TRUSTED_FOLDERS_ENV_KEY)])]
)
