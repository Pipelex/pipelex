"""Centralized, env-tunable ceilings for fetched method packages.

A fetched package is content this process pulled from a remote repository, so its size is
bounded here rather than trusted, and so is what fetching on a miss costs: how many packages one
library load fetches and for how long, how many fetches run at once in the process, how soon a
failed fetch is tried again, how long a tag's commit is relied on before its repository is asked
again and how long a load waits for the answer, and how many fetched copies the installed-methods store keeps. Values are read
once at import time — a change requires a process restart. The pattern mirrors the request-size
ceilings of `pipelex-api`.
"""

from pipelex.system.environment import get_positive_int_env

DEFAULT_MAX_FETCHED_PACKAGE_FILES = 256
DEFAULT_MAX_FETCHED_PACKAGE_TOTAL_KIB = 8 * 1024  # 8 MiB across the selected package
DEFAULT_MAX_FETCHED_PACKAGE_MATCH_STEPS = 5_000_000  # steps one listing spends on its .gitignore and exclude patterns
DEFAULT_MAX_MANIFEST_FILE_KIB = 256  # per METHODS.toml read during package location
DEFAULT_MAX_SCANNED_MANIFESTS = 100  # METHODS.toml files considered per fetched repository
DEFAULT_MAX_FETCHES_PER_LOAD = 32  # distinct packages one library load fetches on a miss
DEFAULT_LOAD_FETCH_SECONDS = 300  # the time one library load spends fetching, all its fetches together
DEFAULT_MAX_CONCURRENT_FETCHES = 2  # fetches running at once in the process, whatever load asked for them
DEFAULT_FAILED_FETCH_RETRY_SECONDS = 60  # how long a reference whose fetch failed is answered with that failure
DEFAULT_TAG_CHECK_SECONDS = 60  # how long the commit a tag names is relied on before its repository is asked again
DEFAULT_TAG_CHECK_TIMEOUT_SECONDS = 10  # how long a load waits to check a tag whose copy it can run already
DEFAULT_MAX_KEPT_FETCHED_PACKAGES = 256  # copies fetched on a miss the installed-methods store keeps
DEFAULT_MAX_KEPT_FETCHED_TOTAL_MIB = 1024  # their bytes together, 1 GiB


MAX_FETCHED_PACKAGE_FILES = get_positive_int_env(env_var="PIPELEX_MAX_FETCHED_PACKAGE_FILES", default=DEFAULT_MAX_FETCHED_PACKAGE_FILES)
MAX_FETCHED_PACKAGE_TOTAL_BYTES = (
    get_positive_int_env(env_var="PIPELEX_MAX_FETCHED_PACKAGE_TOTAL_KIB", default=DEFAULT_MAX_FETCHED_PACKAGE_TOTAL_KIB) * 1024
)
MAX_FETCHED_PACKAGE_MATCH_STEPS = get_positive_int_env(
    env_var="PIPELEX_MAX_FETCHED_PACKAGE_MATCH_STEPS", default=DEFAULT_MAX_FETCHED_PACKAGE_MATCH_STEPS
)
MAX_MANIFEST_FILE_BYTES = get_positive_int_env(env_var="PIPELEX_MAX_MANIFEST_FILE_KIB", default=DEFAULT_MAX_MANIFEST_FILE_KIB) * 1024
MAX_SCANNED_MANIFESTS = get_positive_int_env(env_var="PIPELEX_MAX_SCANNED_MANIFESTS", default=DEFAULT_MAX_SCANNED_MANIFESTS)
MAX_FETCHES_PER_LOAD = get_positive_int_env(env_var="PIPELEX_MAX_FETCHES_PER_LOAD", default=DEFAULT_MAX_FETCHES_PER_LOAD)
LOAD_FETCH_SECONDS = get_positive_int_env(env_var="PIPELEX_LOAD_FETCH_SECONDS", default=DEFAULT_LOAD_FETCH_SECONDS)
MAX_CONCURRENT_FETCHES = get_positive_int_env(env_var="PIPELEX_MAX_CONCURRENT_FETCHES", default=DEFAULT_MAX_CONCURRENT_FETCHES)
FAILED_FETCH_RETRY_SECONDS = get_positive_int_env(env_var="PIPELEX_FAILED_FETCH_RETRY_SECONDS", default=DEFAULT_FAILED_FETCH_RETRY_SECONDS)
TAG_CHECK_SECONDS = get_positive_int_env(env_var="PIPELEX_TAG_CHECK_SECONDS", default=DEFAULT_TAG_CHECK_SECONDS)
TAG_CHECK_TIMEOUT_SECONDS = get_positive_int_env(env_var="PIPELEX_TAG_CHECK_TIMEOUT_SECONDS", default=DEFAULT_TAG_CHECK_TIMEOUT_SECONDS)
MAX_KEPT_FETCHED_PACKAGES = get_positive_int_env(env_var="PIPELEX_MAX_KEPT_FETCHED_PACKAGES", default=DEFAULT_MAX_KEPT_FETCHED_PACKAGES)
MAX_KEPT_FETCHED_TOTAL_BYTES = (
    get_positive_int_env(env_var="PIPELEX_MAX_KEPT_FETCHED_TOTAL_MIB", default=DEFAULT_MAX_KEPT_FETCHED_TOTAL_MIB) * 1024 * 1024
)
