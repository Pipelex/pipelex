from collections.abc import Callable
from pathlib import Path
from typing import ClassVar


class InstalledNotesPackageCases:
    """A consumer bundle and an installed method package it references by address; nothing here is real."""

    METHOD_NAME: ClassVar[str] = "notes"
    DEP_ALIAS: ClassVar[str] = "github.com/invented/notes-lib/notes"

    DEP_MANIFEST: ClassVar[str] = """[package]
name        = "notes"
address     = "github.com/invented/notes-lib"
version     = "1.0.0"
description = "An invented notes library"

[exports.invented_notes]
pipes = ["find_notes"]
"""

    #: The dependency's `NoteSearch` holds a list of its `Note`.
    DEP_BUNDLE: ClassVar[str] = """domain      = "invented_notes"
description = "An invented notes library"

[concept.Note]
description = "One invented note"

[concept.Note.structure]
title = { type = "text", description = "The note's title", required = true }

[concept.NoteSearch]
description = "The notes a search found"

[concept.NoteSearch.structure]
notes = { type = "list", item_type = "concept", item_concept_ref = "invented_notes.Note", description = "The notes found", required = true }

[pipe.find_notes]
type        = "PipeLLM"
description = "Find the notes about a query"
inputs      = { query = "Text" }
output      = "NoteSearch"
prompt      = "Find the notes about $query."
"""

    #: The same package, whose `Note` also names a concept of the package's own dependency, which is never loaded.
    DEP_BUNDLE_NAMING_ITS_OWN_DEPENDENCY: ClassVar[str] = """domain      = "invented_notes"
description = "An invented notes library that depends on another package"

[concept.Note]
description = "One invented note, citing a source from another package"

[concept.Note.structure]
title  = { type = "text", description = "The note's title", required = true }
source = { type = "concept", concept_ref = "github.com/invented/sources-lib/sources->invented_sources.Source", description = "Where it came from" }

[concept.NoteSearch]
description = "The notes a search found"

[concept.NoteSearch.structure]
notes = { type = "list", item_type = "concept", item_concept_ref = "invented_notes.Note", description = "The notes found", required = true }

[pipe.find_notes]
type        = "PipeLLM"
description = "Find the notes about a query"
inputs      = { query = "Text" }
output      = "NoteSearch"
prompt      = "Find the notes about $query."
"""

    #: The consumer's `Digest` has a field typed by the dependency's `Note`, and a field with choices, whose strings name
    #: no class. Its sequence steps into the dependency's pipe too.
    CONSUMER_BUNDLE: ClassVar[str] = """domain      = "invented_consumer"
description = "A consumer of the invented notes library"

[concept.Digest]
description = "A digest built around one note"

[concept.Digest.structure]
note    = { type = "concept", concept_ref = "github.com/invented/notes-lib/notes->invented_notes.Note", description = "The note", required = true }
summary = { type = "text", description = "What the note says", required = true }
tone    = { choices = ["brief", "detailed"], description = "How long the digest runs" }

[pipe.digest_notes]
type        = "PipeSequence"
description = "Find the invented notes about a query, then digest them"
inputs      = { query = "Text" }
output      = "Digest"
steps       = [
  { pipe = "github.com/invented/notes-lib/notes->invented_notes.find_notes", result = "found_notes" },
  { pipe = "write_digest", result = "digest" },
]

[pipe.write_digest]
type        = "PipeLLM"
description = "Digest the notes found about a query"
inputs      = { query = "Text" }
output      = "Digest"
prompt      = "Digest the notes about $query."
"""


class ProbePackageCases:
    """An installed method package whose sequence calls its own helper, and consumers of it; nothing here is real.

    The helpers' descriptions say whose they are, so a graph or a resolved pipe tells which one a call reached.
    """

    METHOD_NAME: ClassVar[str] = "probe"
    DEP_ALIAS: ClassVar[str] = "github.com/invented/probe-lib/probe"

    MANIFEST_EXPORTING_EVERYTHING: ClassVar[str] = """[package]
name        = "probe"
address     = "github.com/invented/probe-lib"
version     = "1.0.0"
description = "An invented probe package"

[exports.probe_dep]
pipes = ["entry", "helper"]
"""

    MANIFEST_EXPORTING_ONLY_THE_ENTRY: ClassVar[str] = """[package]
name        = "probe"
address     = "github.com/invented/probe-lib"
version     = "1.0.0"
description = "An invented probe package"

[exports.probe_dep]
pipes = ["entry"]
"""

    #: `entry` calls its own `helper` by bare code, the way a package is authored. `orphan` is reached by nothing,
    #: and names a model no deck defines, so building it would refuse.
    DEP_BUNDLE: ClassVar[str] = """domain      = "probe_dep"
description = "An invented probe package"

[pipe.entry]
type        = "PipeSequence"
description = "Run the dependency's own helper"
inputs      = { data = "Text" }
output      = "Text"
steps       = [{ pipe = "helper", result = "helped" }]

[pipe.helper]
type        = "PipeLLM"
description = "DEPENDENCY helper"
inputs      = { data = "Text" }
output      = "Text"
prompt      = "DEPENDENCY helper: $data"

[pipe.orphan]
type        = "PipeLLM"
description = "A private pipe nothing reaches"
inputs      = { data = "Text" }
output      = "Text"
model       = "no_such_model_anywhere"
prompt      = "Orphan: $data"
"""

    #: The same package with `entry` naming its helper through the package's own alias and no domain, `alias->helper`.
    DEP_BUNDLE_CALLING_ITS_HELPER_BY_ALIAS: ClassVar[str] = DEP_BUNDLE.replace(
        'steps       = [{ pipe = "helper", result = "helped" }]',
        f'steps       = [{{ pipe = "{DEP_ALIAS}->helper", result = "helped" }}]',
    )

    #: The same package with `helper` a PipeFunc naming a function of a module its package does not hold, so it fails to build.
    DEP_BUNDLE_WITH_AN_UNBUILDABLE_HELPER: ClassVar[str] = DEP_BUNDLE.replace(
        'type        = "PipeLLM"\ndescription = "DEPENDENCY helper"\ninputs      = { data = "Text" }\n'
        'output      = "Text"\nprompt      = "DEPENDENCY helper: $data"',
        'type          = "PipeFunc"\ndescription   = "DEPENDENCY helper"\ninputs        = { data = "Text" }\n'
        'output        = "Text"\nfunction_name = "probe_funcs.no_such_function_anywhere"',
    )

    #: A consumer whose sequence calls the package's entry.
    CONSUMER_BUNDLE: ClassVar[str] = """domain      = "probe_consumer"
description = "A consumer of the invented probe package"
main_pipe   = "go"

[pipe.go]
type        = "PipeSequence"
description = "Call the probe package"
inputs      = { data = "Text" }
output      = "Text"
steps       = [{ pipe = "github.com/invented/probe-lib/probe->probe_dep.entry", result = "out" }]
"""

    #: A second consumer bundle declaring the dependency's `domain.code` for its own helper.
    CONSUMER_HELPER_BUNDLE: ClassVar[str] = """domain      = "probe_dep"
description = "The consumer's own pipes in a domain named like the dependency's"

[pipe.helper]
type        = "PipeLLM"
description = "CONSUMER helper"
inputs      = { data = "Text" }
output      = "Text"
prompt      = "CONSUMER helper: $data"
"""

    #: A consumer pipe of the dependency's own `domain.code`, `probe_dep.entry`, wrapping the dependency's entry.
    CONSUMER_ENTRY_WRAPPING_THE_DEPENDENCY_BUNDLE: ClassVar[str] = """domain      = "probe_dep"
description = "The consumer's own entry, in a domain named like the dependency's"

[pipe.entry]
type        = "PipeSequence"
description = "Wrap the dependency's entry of the same domain and code"
inputs      = { data = "Text" }
output      = "Text"
steps       = [{ pipe = "github.com/invented/probe-lib/probe->probe_dep.entry", result = "out" }]
"""

    @classmethod
    def consumer_calling(cls, *, pipe_ref: str) -> str:
        """A consumer whose single step names `pipe_ref`."""
        return f"""domain      = "probe_consumer"
description = "A consumer naming one pipe of the probe package"

[pipe.go]
type        = "PipeSequence"
description = "Call one pipe"
inputs      = {{ data = "Text" }}
output      = "Text"
steps       = [{{ pipe = "{pipe_ref}", result = "out" }}]
"""


class TwoPackagesSharingADomainCases:
    """Two installed packages that both declare `shared.entry` calling `shared.helper`; nothing here is real."""

    PACKAGES: ClassVar[dict[str, str]] = {"left": "github.com/invented/left-lib/left", "right": "github.com/invented/right-lib/right"}

    @classmethod
    def manifest(cls, *, name: str) -> str:
        return f"""[package]
name        = "{name}"
address     = "github.com/invented/{name}-lib"
version     = "1.0.0"
description = "An invented package named {name}"
"""

    @classmethod
    def bundle(cls, *, name: str) -> str:
        return f"""domain      = "shared"
description = "The {name} package's shared domain"

[pipe.entry]
type        = "PipeSequence"
description = "Run the {name} package's helper"
inputs      = {{ data = "Text" }}
output      = "Text"
steps       = [{{ pipe = "helper", result = "helped" }}]

[pipe.helper]
type        = "PipeLLM"
description = "{name.upper()} helper"
inputs      = {{ data = "Text" }}
output      = "Text"
prompt      = "{name} helper: $data"
"""

    CONSUMER_BUNDLE: ClassVar[str] = """domain      = "two_consumer"
description = "A consumer of both invented packages"

[pipe.go]
type        = "PipeSequence"
description = "Call both packages"
inputs      = { data = "Text" }
output      = "Text"
steps       = [
  { pipe = "github.com/invented/left-lib/left->shared.entry", result = "from_left" },
  { pipe = "github.com/invented/right-lib/right->shared.entry", result = "out" },
]
"""


class TwoDomainPackageCases:
    """An installed package with two domains declaring the same pipe code, exporting only one of them; nothing here is real."""

    METHOD_NAME: ClassVar[str] = "twodom"
    DEP_ALIAS: ClassVar[str] = "github.com/invented/twodom-lib/twodom"

    MANIFEST: ClassVar[str] = """[package]
name        = "twodom"
address     = "github.com/invented/twodom-lib"
version     = "1.0.0"
description = "An invented two-domain package"

[exports.dom_a]
pipes = ["x"]
"""

    BUNDLE_A: ClassVar[str] = """domain      = "dom_a"
description = "The exported domain"

[pipe.x]
type        = "PipeSequence"
description = "Call the other domain's x"
inputs      = { data = "Text" }
output      = "Text"
steps       = [{ pipe = "dom_b.x", result = "out" }]
"""

    BUNDLE_B: ClassVar[str] = """domain      = "dom_b"
description = "The private domain"

[pipe.x]
type        = "PipeLLM"
description = "The private domain's x"
inputs      = { data = "Text" }
output      = "Text"
prompt      = "x: $data"
"""


class FailedExportWithAPrivateNamesakeCases:
    """A probe package whose exported `dom_a.x` fails to build while a private `dom_b.x` of the same code loads; nothing here is real.

    `dom_a.entry` names `x` through the package's own alias and no domain, and `dom_a.other` reaches the private `dom_b.x`.
    """

    MANIFEST: ClassVar[str] = """[package]
name        = "probe"
address     = "github.com/invented/probe-lib"
version     = "1.0.0"
description = "An invented probe package"

[exports.dom_a]
pipes = ["x", "entry", "other"]
"""

    BUNDLE_A: ClassVar[str] = """domain      = "dom_a"
description = "The exported domain"

[pipe.x]
type          = "PipeFunc"
description   = "The exported x, which fails to build"
inputs        = { data = "Text" }
output        = "Text"
function_name = "probe_funcs.no_such_function_anywhere"

[pipe.entry]
type        = "PipeSequence"
description = "Call x by the package's alias and its bare code"
inputs      = { data = "Text" }
output      = "Text"
steps       = [{ pipe = "github.com/invented/probe-lib/probe->x", result = "out" }]

[pipe.other]
type        = "PipeSequence"
description = "Reach the private domain's x"
inputs      = { data = "Text" }
output      = "Text"
steps       = [{ pipe = "dom_b.x", result = "out" }]
"""

    BUNDLE_B: ClassVar[str] = """domain      = "dom_b"
description = "The private domain"

[pipe.x]
type        = "PipeLLM"
description = "The private x"
inputs      = { data = "Text" }
output      = "Text"
prompt      = "private x: $data"
"""


class LedgerPackageCases:
    """An installed method package whose sequence binds fields of its own `Invoice`, and consumers binding the same; nothing here is real.

    A package's concept reaches a consumer's sequence as the output of one of the package's pipes, or as a field the consumer types
    with the package's alias. Its concepts are held in the consumer's library only under that alias, so a binding walking them must
    read them there, and never a consumer concept spelled the same.
    """

    METHOD_NAME: ClassVar[str] = "ledger"
    DEP_ALIAS: ClassVar[str] = "github.com/invented/ledger-lib/ledger"

    DEP_MANIFEST: ClassVar[str] = """[package]
name        = "ledger"
address     = "github.com/invented/ledger-lib"
version     = "1.0.0"
description = "An invented ledger package"

[exports.invented_ledger]
pipes = ["make_invoice", "read_invoice", "write_line"]
"""

    DEP_BUNDLE: ClassVar[str] = """domain      = "invented_ledger"
description = "An invented ledger package"

[concept.Supplier]
description = "Who sent an invoice"

[concept.Supplier.structure]
name = { type = "text", description = "The supplier's name", required = true }

[concept.Invoice]
description = "An invoice kept in the ledger"

[concept.Invoice.structure]
total    = { type = "number", description = "The amount due, in euros", required = true }
supplier = { type = "concept", concept_ref = "Supplier", description = "Who sent it", required = true }

[pipe.make_invoice]
type        = "PipeCompose"
description = "Writes out an invoice for an amount and a supplier"
inputs      = { amount = "Number", sender = "Text" }
output      = "Invoice"

[pipe.make_invoice.construct]
total    = { from = "amount.number" }
supplier = { name = { from = "sender.text" } }

[pipe.write_line]
type        = "PipeCompose"
description = "Writes the ledger line of a supplier and an amount"
inputs      = { supplier_name = "Text", total_amount = "Number" }
output      = "Text"
template    = "$supplier_name: $total_amount euros"

[pipe.read_invoice]
type        = "PipeSequence"
description = "Binds the supplier's name and the total of an invoice, then writes its ledger line"
inputs      = { invoice = "Invoice" }
output      = "Text"
steps       = [
  { from = "invoice.supplier.name", result = "supplier_name" },
  { from = "invoice.total", result = "total_amount" },
  { pipe = "write_line", result = "line" },
]
"""

    #: The consumer binds the fields of an invoice the package makes, and has the package read one with its own bindings.
    CONSUMER_BUNDLE: ClassVar[str] = """domain      = "invented_books"
description = "A consumer of the invented ledger package"

[pipe.check_invoice]
type        = "PipeSequence"
description = "Has the package make an invoice, binds its fields, then writes the package's ledger line"
inputs      = { amount = "Number", sender = "Text" }
output      = "Text"
steps       = [
  { pipe = "github.com/invented/ledger-lib/ledger->invented_ledger.make_invoice", result = "invoice" },
  { from = "invoice.supplier.name", result = "supplier_name" },
  { from = "invoice.total", result = "total_amount" },
  { pipe = "github.com/invented/ledger-lib/ledger->invented_ledger.write_line", result = "line" },
]

[pipe.relay_invoice]
type        = "PipeSequence"
description = "Has the package make an invoice and read it with its own bindings"
inputs      = { amount = "Number", sender = "Text" }
output      = "Text"
steps       = [
  { pipe = "github.com/invented/ledger-lib/ledger->invented_ledger.make_invoice", result = "invoice" },
  { pipe = "github.com/invented/ledger-lib/ledger->invented_ledger.read_invoice", result = "line" },
]
"""

    #: A consumer bundle declaring `invented_ledger.Invoice` and `invented_ledger.Supplier` of its own, with other fields, and a
    #: concept of its own whose field the consumer types with the package's `Invoice`.
    CONSUMER_NAMESAKE_BUNDLE: ClassVar[str] = """domain      = "invented_ledger"
description = "The consumer's own concepts, in a domain named like the package's"

[concept.Supplier]
description = "The consumer's own idea of a supplier"

[concept.Supplier.structure]
city = { type = "text", description = "Where the supplier is", required = true }

[concept.Invoice]
description = "The consumer's own idea of an invoice"

[concept.Invoice.structure]
amount   = { type = "number", description = "The amount, in the consumer's words", required = true }
supplier = { type = "concept", concept_ref = "Supplier", description = "Who sent it", required = true }

[concept.Filing]
description = "The consumer's filing of an invoice the package keeps"

[concept.Filing.structure.invoice]
type        = "concept"
concept_ref = "github.com/invented/ledger-lib/ledger->invented_ledger.Invoice"
description = "The invoice filed"
required    = true

[pipe.read_own_invoice]
type        = "PipeSequence"
description = "Binds the fields of the consumer's own invoice"
inputs      = { invoice = "Invoice" }
output      = "Text"
steps       = [
  { from = "invoice.amount", result = "amount" },
  { from = "invoice.supplier.city", result = "city" },
]

[pipe.read_filing]
type        = "PipeSequence"
description = "Binds the supplier's name off the package's invoice a filing holds"
inputs      = { filing = "Filing" }
output      = "Text"
steps       = [
  { from = "filing.invoice.supplier.name", result = "supplier_name" },
]
"""


class FetchedDependencyLockCases:
    """A calling method, the package it calls by address and fetches on a miss, and the locks it could carry; nothing here is real."""

    DEP_ALIAS: ClassVar[str] = "github.com/pipelex-tests/fom-lock-methods/scoring"

    DEP_MANIFEST: ClassVar[str] = """[package]
name        = "scoring"
address     = "github.com/pipelex-tests/fom-lock-methods"
version     = "0.1.0"
description = "An invented scoring package a locked method fetches"

[exports.fom_lock_scoring]
pipes = ["compute"]
"""

    DEP_BUNDLE: ClassVar[str] = """domain      = "fom_lock_scoring"
description = "An invented scoring package"

[pipe.compute]
type        = "PipeLLM"
description = "Compute a score"
inputs      = { item = "Text" }
output      = "Text"
prompt      = "Score: $item"
"""

    CALLER_MANIFEST: ClassVar[str] = """[package]
address     = "github.com/pipelex-tests/locked-caller"
version     = "1.0.0"
description = "An invented method whose lock pins what it fetches"
"""

    @classmethod
    def caller_calling(cls, *, pipe_ref: str, domain: str = "fom_lock_caller") -> str:
        """The calling method's bundle, in `domain`, whose single step names `pipe_ref`."""
        return f"""domain      = "{domain}"
description = "A method calling a fetched package"

[pipe.go]
type        = "PipeSequence"
description = "Call the fetched package"
inputs      = {{ item = "Text" }}
output      = "Text"
steps       = [{{ pipe = "{pipe_ref}", result = "score" }}]
"""

    @classmethod
    def lock_naming(cls, *, address: str, digest: str) -> str:
        """A `methods.lock` holding one entry, for `address` at the package's version with the tree digest `digest`."""
        return f'["{address}"]\nversion = "0.1.0"\ndigest  = "{digest}"\nsource  = "https://github.com/pipelex-tests/fom-lock-methods.git"\n'

    @classmethod
    def legacy_lock_naming(cls, *, address: str) -> str:
        """A `methods.lock` written before tree digests, its entry recording a `hash`."""
        return f'["{address}"]\nversion = "0.1.0"\nhash    = "sha256:{"c" * 64}"\nsource  = "https://github.com/pipelex-tests/fom-lock-methods.git"\n'


def _bundle_with_input_count(count: int) -> str:
    return f"""domain = "declared_counts"
description = "A pipe taking a fixed number of texts"
main_pipe = "summarize_items"

[pipe.summarize_items]
type = "PipeLLM"
description = "Summarize the texts"
inputs = {{ items = "Text[{count}]" }}
output = "Text"
prompt = '''Summarize these texts:

@items
'''
"""


def _bundle_with_output_count(count: int) -> str:
    return f"""domain = "declared_counts"
description = "A pipe producing a fixed number of texts"
main_pipe = "make_ideas"

[pipe.make_ideas]
type = "PipeLLM"
description = "Make ideas"
inputs = {{ topic = "Text" }}
output = "Text[{count}]"
prompt = "Give ideas about $topic"
"""


def _bundle_with_step_count(count: int) -> str:
    return f"""domain = "declared_counts"
description = "A sequence asking a step for a fixed number of texts"
main_pipe = "brainstorm"

[pipe.brainstorm]
type = "PipeSequence"
description = "Brainstorm"
inputs = {{ topic = "Text" }}
output = "Text[]"
steps = [{{ pipe = "make_ideas", result = "ideas", nb_output = {count} }}]

[pipe.make_ideas]
type = "PipeLLM"
description = "Make ideas"
inputs = {{ topic = "Text" }}
output = "Text[]"
prompt = "Give ideas about $topic"
"""


def _bundle_batching_lists(count: int) -> str:
    return f"""domain = "declared_counts"
description = "A batch over a fixed list, each branch building a fixed list of its own"
main_pipe = "expand_all"

[pipe.expand_item]
type = "PipeLLM"
description = "Expand one text"
inputs = {{ item = "Text" }}
output = "Text[{count}]"
prompt = "Expand $item"

[pipe.expand_all]
type = "PipeBatch"
description = "Expand each text"
inputs = {{ items = "Text[{count * 2}]" }}
output = "Text[]"
branch_pipe_code = "expand_item"
input_list_name = "items"
input_item_name = "item"
"""


class DeclaredItemCountCases:
    """One bundle builder per spelling of a declared item count, with the slot its refusal names."""

    #: A method on variable lists only, whose dry-run lengths are the dry run's own defaults.
    DECLARING_NO_COUNT: ClassVar[str] = """domain = "declared_counts"
description = "Pipes on variable lists, declaring no count"
main_pipe = "summarize_list"

[pipe.summarize_list]
type = "PipeLLM"
description = "Summarize the texts"
inputs = { items = "Text[]" }
output = "Text[]"
prompt = "Summarize these texts: $items"
"""

    #: A batch over `Text[2N]` whose branch outputs `Text[N]`: each slot is small, their product is not.
    BATCHING_LISTS: ClassVar[Callable[[int], str]] = _bundle_batching_lists

    SPELLINGS: ClassVar[list[tuple[str, Callable[[int], str], str]]] = [
        ("input Concept[N]", _bundle_with_input_count, "the input 'items' of the pipe 'summarize_items'"),
        ("output Concept[N]", _bundle_with_output_count, "the output of the pipe 'make_ideas'"),
        ("step nb_output", _bundle_with_step_count, "the step running pipe 'make_ideas' in the pipe 'brainstorm'"),
    ]

    PAST_ANY_RUNTIME: ClassVar[list[tuple[str, Callable[[int], str], str]]] = [
        ("input Concept[N]", _bundle_with_input_count, "more than any runtime allows"),
        ("output Concept[N]", _bundle_with_output_count, "more than any runtime allows"),
        ("step nb_output", _bundle_with_step_count, "more than any runtime allows"),
    ]


class ConceptCycleCases:
    """Bundles whose concepts reference one another in a cycle, one per shape of cycle."""

    #: Two concepts naming each other.
    TWO_CONCEPTS: ClassVar[str] = """
domain = "testapp"
description = "Test domain with cyclic dependencies"

[concept.A]
description = "Concept A references B"

[concept.A.structure]
b_ref = { type = "concept", concept_ref = "testapp.B", description = "Reference to B" }

[concept.B]
description = "Concept B references A - creating a cycle"

[concept.B.structure]
a_ref = { type = "concept", concept_ref = "testapp.A", description = "Reference to A" }
"""

    #: A concept naming itself.
    SELF_REFERENCE: ClassVar[str] = """
domain = "testapp"
description = "Test domain with self-referencing concept"

[concept.Node]
description = "A node that references itself"

[concept.Node.structure]
name = { type = "text", description = "Node name" }
parent = { type = "concept", concept_ref = "testapp.Node", description = "Parent node" }
"""

    #: A cycle through three concepts: A -> B -> C -> A.
    THREE_CONCEPTS: ClassVar[str] = """
domain = "testapp"
description = "Test domain with three-concept cycle"

[concept.A]
description = "Concept A references B"

[concept.A.structure]
b_ref = { type = "concept", concept_ref = "testapp.B", description = "Reference to B" }

[concept.B]
description = "Concept B references C"

[concept.B.structure]
c_ref = { type = "concept", concept_ref = "testapp.C", description = "Reference to C" }

[concept.C]
description = "Concept C references A - completing the cycle"

[concept.C.structure]
a_ref = { type = "concept", concept_ref = "testapp.A", description = "Reference to A" }
"""

    #: A cycle through many concepts: A -> B -> C -> D -> E -> A.
    LONG_CHAIN: ClassVar[str] = """
domain = "testapp"
description = "Test domain with long chain cycle"

[concept.A]
description = "Concept A"
[concept.A.structure]
next = { type = "concept", concept_ref = "testapp.B", description = "Next" }

[concept.B]
description = "Concept B"
[concept.B.structure]
next = { type = "concept", concept_ref = "testapp.C", description = "Next" }

[concept.C]
description = "Concept C"
[concept.C.structure]
next = { type = "concept", concept_ref = "testapp.D", description = "Next" }

[concept.D]
description = "Concept D"
[concept.D.structure]
next = { type = "concept", concept_ref = "testapp.E", description = "Next" }

[concept.E]
description = "Concept E - cycles back to A"
[concept.E.structure]
next = { type = "concept", concept_ref = "testapp.A", description = "Back to A" }
"""

    #: A cycle one side of which is a list field.
    THROUGH_LIST_FIELD: ClassVar[str] = """
domain = "testapp"
description = "Test domain with cycle through list field"

[concept.Parent]
description = "A parent with children"

[concept.Parent.structure]
name = { type = "text", description = "Parent name" }
children = { type = "list", item_type = "concept", item_concept_ref = "testapp.Child", description = "Children" }

[concept.Child]
description = "A child that references back to parent"

[concept.Child.structure]
name = { type = "text", description = "Child name" }
parent = { type = "concept", concept_ref = "testapp.Parent", description = "Reference back to parent" }
"""

    #: A cycle away from the start: A -> B -> C -> D, then D -> E -> F -> D.
    PARTIAL_CYCLE_IN_GRAPH: ClassVar[str] = """
domain = "testapp"
description = "Test domain with cycle deeper in the graph"

[concept.A]
description = "Entry point"
[concept.A.structure]
next = { type = "concept", concept_ref = "testapp.B", description = "To B" }

[concept.B]
description = "Intermediate"
[concept.B.structure]
next = { type = "concept", concept_ref = "testapp.C", description = "To C" }

[concept.C]
description = "Leads to cycle"
[concept.C.structure]
next = { type = "concept", concept_ref = "testapp.D", description = "To D" }

[concept.D]
description = "Start of cycle"
[concept.D.structure]
next = { type = "concept", concept_ref = "testapp.E", description = "To E" }

[concept.E]
description = "Middle of cycle"
[concept.E.structure]
next = { type = "concept", concept_ref = "testapp.F", description = "To F" }

[concept.F]
description = "Completes cycle back to D"
[concept.F.structure]
next = { type = "concept", concept_ref = "testapp.D", description = "Back to D" }
"""

    ALL: ClassVar[list[tuple[str, str]]] = [
        ("two_concepts", TWO_CONCEPTS),
        ("self_reference", SELF_REFERENCE),
        ("three_concepts", THREE_CONCEPTS),
        ("long_chain", LONG_CHAIN),
        ("through_list_field", THROUGH_LIST_FIELD),
        ("partial_cycle_in_graph", PARTIAL_CYCLE_IN_GRAPH),
    ]


class AddressRefinesCases:
    """The invoicing package of `tests/data/packages/shipped_methods/`, and consumers naming its concepts by address."""

    PACKAGES_DIR: ClassVar[Path] = Path("tests/data/packages")
    #: Laid out like `.mthds/methods/`.
    SHIPPED_METHODS_DIR: ClassVar[Path] = PACKAGES_DIR / "shipped_methods"

    DEP_ALIAS: ClassVar[str] = "github.com/mthds/invoicing-lib/invoicing"
    INVOICE_REF: ClassVar[str] = f"{DEP_ALIAS}->pkg_test_invoicing.PkgTestInvoice"
    #: The label a consumer's text is loaded under, which every refusal of it names.
    CONSUMER_SOURCE: ClassVar[str] = "taxes.mthds"

    _FIELD_CONSUMER: ClassVar[str] = """domain      = "pkg_test_taxes"
description = "A consumer whose only mention of the invoicing library is a structure field"

[concept.PkgTestTaxFile]
description = "What a tax office keeps"

[concept.PkgTestTaxFile.structure]
invoice = { FIELD, description = "What it keeps", required = true }
"""

    STRUCTURE_FIELD_ONLY: ClassVar[str] = _FIELD_CONSUMER.replace("FIELD", f'type = "concept", concept_ref = "{INVOICE_REF}"')
    STRUCTURE_LIST_ITEM_ONLY: ClassVar[str] = _FIELD_CONSUMER.replace(
        "FIELD", f'type = "list", item_type = "concept", item_concept_ref = "{INVOICE_REF}"'
    )

    @classmethod
    def refining_only(cls) -> str:
        """The consumer whose only mention of the package is what its concepts refine."""
        return (cls.PACKAGES_DIR / "refining_by_address" / "taxes.mthds").read_text(encoding="utf-8")

    @classmethod
    def refining_and_calling(cls) -> str:
        """The consumer that also calls the package's pipe, then reads an inherited field by a binding step and by a template."""
        return (cls.PACKAGES_DIR / "refining_and_calling_by_address" / "taxes.mthds").read_text(encoding="utf-8")

    @classmethod
    def consumer_refining(cls, *, refines: str) -> str:
        """A consumer with one concept, refining `refines`."""
        return f"""domain      = "pkg_test_taxes"
description = "A consumer refining one concept of another package"

[concept.PkgTestTaxedInvoice]
description = "An invoice with its tax worked out"
refines     = "{refines}"
"""
