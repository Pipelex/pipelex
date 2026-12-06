"""Centralized, env-tunable ceilings on what reading and compiling a template may cost a process.

Every template a process reads, a method's or Pipelex's own, is parsed by `parse_jinja2_template`, and the parsed
tree is what Jinja2 compiles to Python: the memory that compile takes grows with the number of nodes in the tree,
about ten kilobytes a node, while static text costs almost nothing. The read paths parsed from each template are
kept for the life of the process (`parse_jinja2_read_paths`), within a byte budget. Values are read once at import
time — a change requires a process restart. The pattern mirrors the request-size ceilings of `pipelex-api`.
"""

from pipelex.system.environment import get_positive_int_env

# The most nodes a parsed template may hold, far more than any template written by hand holds (a few hundred at
# most), so that compiling a template accepted takes on the order of a hundred megabytes at the very worst.
DEFAULT_MAX_TEMPLATE_NODES = 10_000
# The bytes the read paths of the templates a process has read may hold in all, and the most one template's may
# hold to be kept at all: a template past it has its paths parsed again at each reading.
DEFAULT_READ_PATHS_CACHE_KIB = 32 * 1024
DEFAULT_READ_PATHS_CACHE_ENTRY_KIB = 1024


MAX_TEMPLATE_NODES = get_positive_int_env(env_var="PIPELEX_MAX_TEMPLATE_NODES", default=DEFAULT_MAX_TEMPLATE_NODES)
READ_PATHS_CACHE_BYTES = get_positive_int_env(env_var="PIPELEX_READ_PATHS_CACHE_KIB", default=DEFAULT_READ_PATHS_CACHE_KIB) * 1024
READ_PATHS_CACHE_ENTRY_BYTES = get_positive_int_env(env_var="PIPELEX_READ_PATHS_CACHE_ENTRY_KIB", default=DEFAULT_READ_PATHS_CACHE_ENTRY_KIB) * 1024
