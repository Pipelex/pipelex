---
description: "Refine concepts to create specialized subtypes that inherit structure while adding semantic specificity to your declarative AI workflows."
---

# Refining Concepts

Concept refinement allows you to create more specific versions of existing concepts while inheriting their structure. This provides semantic clarity and type safety for domain-specific methods.

## What is Concept Refinement?

Refinement is the process of creating a specialized concept from a more general one. When you refine a concept, the new concept:

- **Inherits the structure** of the base concept
- **Adds semantic specificity** to clarify its purpose

Think of it as creating a subtype: an `Invoice` is a specific kind of `Document`, and a `Photo` is a specific kind of `Image`.

## Why Refine Concepts?

### 1. Semantic Clarity

Refined concepts make your pipeline's intent explicit:

```toml
# ❌ Less clear
[pipe.process_invoice]
inputs = { invoice = "Document" }

# ✅ More clear
[pipe.process_invoice]
inputs = { invoice = "Invoice" }
```

### 2. Self-Documenting Code

```toml
[pipe.extract_contract_terms]
type = "PipeLLM"
description = "Extract key terms from a contract"
inputs = { contract = "Contract" }  # Clear what type of document is expected
output = "ContractTerms"
prompt = "Extract the key terms from this contract:\n@contract"
```

### 3. Domain-Specific Methods

Build pipelines tailored to specific use cases:

```toml
domain = "finance"

[concept.Invoice]
description = "A commercial invoice"
refines = "Document"

[concept.Receipt]
description = "Proof of payment"
refines = "Document"

[pipe.process_invoice]
type = "PipeLLM"
inputs = { invoice = "Invoice" }
output = "InvoiceData"
# ... invoice-specific processing

[pipe.process_receipt]
type = "PipeLLM"
inputs = { receipt = "Receipt" }
output = "ReceiptData"
# ... receipt-specific processing
```

### 4. Type Validation

Using specific concept names helps catch errors early:

```toml
[pipe.analyze_invoice]
inputs = { invoice = "Invoice" }  # Only accepts Invoice
output = "Analysis"
```

## Current Limitations

!!! warning "No structure on refined concepts (For Now)"
    When you refine a concept, you **cannot** also define a `structure` — neither by naming a structure class nor with an inline `[concept.X.structure]` table. The validator rejects the combination: a concept cannot have both `refines` and `structure`. This limitation will be lifted in future releases.
    
    **Not allowed:**
```toml
[concept.Invoice]
description = "A commercial invoice"
refines = "Document"
structure = "InvoiceModel"  # ❌ Not allowed: refines and structure are mutually exclusive
```

```toml
[concept.Invoice]
description = "A commercial invoice"
refines = "Document"

[concept.Invoice.structure]  # ❌ Not allowed: an inline table is the same structure field
invoice_number = "Invoice ID"
```

**Allowed:**
```toml
[concept.Invoice]
description = "A commercial invoice"
refines = "Document"  # ✅ Inherits DocumentContent structure
```

## Basic Refinement Syntax

Define a refined concept using the `refines` field:

```toml
[concept.ConceptName]
description = "Description of the refined concept"
refines = "BaseConceptName"
```

For concepts in a different domain, use the fully qualified reference:

```toml
[concept.SpecializedConcept]
description = "A more specialized version of an existing concept"
refines = "otherdomain.BaseConceptName"
```

### Refining Document

```toml
[concept.Invoice]
description = "A commercial document issued by a seller to a buyer"
refines = "Document"

[concept.Contract]
description = "A legally binding agreement between parties"
refines = "Document"
```

Both concepts inherit the `DocumentContent` structure (with a `url` field) but represent semantically distinct document types.

### Refining Image

```toml
[concept.ProductPhoto]
description = "A photograph of a product for marketing purposes"
refines = "Image"

[concept.Screenshot]
description = "A screen capture image"
refines = "Image"
```

Each inherits `ImageContent` structure (url, caption, mime_type, etc.) with specific semantic meaning.

### Refining Text

```toml
[concept.Article]
description = "A written composition on a specific topic"
refines = "Text"

[concept.Summary]
description = "A condensed version of a longer text"
refines = "Text"
```

### Refining JSON

Data you already have as JSON objects is best named by a concept refining `JSON`. It takes the object exactly as you have it, with no structure to write, and its name and description say what the object means. See [Choosing among `Anything`, `JSON` and `Dynamic`](native-concepts.md#choosing-among-anything-json-and-dynamic).

```toml
[concept.Order]
description = "A customer order, as the shop's API returns it"
refines = "JSON"
```

### Building Concept Hierarchies

You can build hierarchies by refining concepts that have their own structures. The refined concept inherits the structure from the base concept:

```toml
domain = "crm"

# Base concept with structure
[concept.Customer]
description = "A customer in our system"

[concept.Customer.structure]
name = { type = "text", required = true, description = "Customer name" }
email = { type = "text", required = true, description = "Customer email" }

# Refined concept - inherits Customer's structure
[concept.VIPCustomer]
description = "A VIP customer with special privileges"
refines = "Customer"

# Another refined concept from the same base
[concept.InactiveCustomer]
description = "A customer who has not been active recently"
refines = "Customer"
```

Both `VIPCustomer` and `InactiveCustomer` will have access to the `name` and `email` fields defined in `Customer`. When you create content for these concepts, it will be compatible with the base `Customer` structure.

## Cross-Package Refinement

You can refine a concept that another method package declares. Your concept inherits the fields of the package's concept, and you specialize it without modifying the package.

### Syntax

Use the `->` cross-package reference operator in the `refines` field, after the package's address:

```toml
[concept.RefinedConcept]
description = "A more specialized version of another package's concept"
refines = "github.com/owner/repository/package->domain.BaseConceptCode"
```

| Part | Description |
|------|-------------|
| `github.com/owner/repository/package` | The package's address: the `address` of its `METHODS.toml`, followed by its `name`. An `@<tag>` after it pins a version. |
| `->` | Cross-package reference operator |
| `domain` | The dot-separated domain path inside the package |
| `BaseConceptCode` | The `PascalCase` concept code to refine |

### Full Example

Suppose a scoring library defines a `WeightedScore` concept:

**The package** (`github.com/acme/scoring-lib/scoring`):

```toml title="METHODS.toml"
[package]
name = "scoring"
address = "github.com/acme/scoring-lib"
version = "2.0.0"
description = "Scoring utilities."

[exports.scoring]
pipes = ["compute_weighted_score"]
```

```toml title="scoring.mthds"
domain = "scoring"

[concept.WeightedScore]
description = "A weighted score result"

[concept.WeightedScore.structure]
score = { type = "number", description = "The weighted score", required = true }
rationale = { type = "text", description = "Why this score" }

[pipe.compute_weighted_score]
type = "PipeLLM"
description = "Compute a weighted score"
inputs = { item = "Text" }
output = "WeightedScore"
prompt = "Compute a weighted score for: $item"
```

**Your bundle**:

```toml title="analysis.mthds"
domain = "analysis"
main_pipe = "analyze_item"

[concept.DetailedScore]
description = "A score computed with a detailed analysis"
refines = "github.com/acme/scoring-lib/scoring->scoring.WeightedScore"

[pipe.analyze_item]
type = "PipeSequence"
description = "Score an item in detail, then report the score"
inputs = { item = "Text" }
output = "Text"
steps = [
    { pipe = "compute_detailed_score", result = "detailed" },
    { pipe = "report_score", result = "report" },
]

[pipe.compute_detailed_score]
type = "PipeLLM"
description = "Compute a detailed score"
inputs = { item = "Text" }
output = "DetailedScore"
prompt = "Compute a detailed score for: $item"

[pipe.report_score]
type = "PipeCompose"
description = "Write the score on one line"
inputs = { detailed = "DetailedScore" }
output = "Text"
template = "Score: {{ detailed.score }}"
```

`DetailedScore` inherits the `score` and `rationale` fields of `WeightedScore`: the model fills them, and later steps read them, as `detailed.score` above. A package's concept with a description alone holds a text, so a concept refining it holds a text too.

### How the Package Is Found

The `refines` is enough to load the package: none of your pipes has to call one of the package's. It is looked up like a package a pipe calls, among the packages shipped with your method and the installed ones, then fetched when neither holds it (see [Include by Address](../packages.md#include-by-address-fetch-on-miss)). Any concept of the package can be refined, whatever pipes its `METHODS.toml` exports.

### When the Concept Cannot Be Found

A `refines` that names nothing refuses the bundle, and the error is located on `concept.<YourConcept>.refines`:

- **The part before `->` is not a package address**, as in `scoring->scoring.WeightedScore`: no package can be loaded for it, and the error is `method.concept_unresolved`. Write the package's full address.
- **The package declares no such concept**: the error is `method.concept_unresolved` too. Check the domain and the concept code.
- **The package itself cannot be found or fetched**: the error is `method.dependency_missing`, as for a pipe that calls it.

!!! note "A package's own dependencies"
    Pipelex loads the packages your bundles name, not those a package names in turn. When the concept you refine itself refines a concept of a third package, your concept does not get the fields of that third one. When it holds one in a field, your concept inherits that field, and fails when it is first used. Naming the third package in your bundle too, in a field of one of your concepts for example, loads it.

!!! warning "Runs on Temporal workers"
    A Temporal worker receives the method without the packages it names, so there a concept refining a package's concept still has none of the inherited fields.

For more on how packages and cross-package references work, see [Packages](../packages.md#cross-package-references).

## Type Compatibility

Understanding how refined concepts interact with pipe inputs is crucial.

### How Refinement Affects Type Checking

!!! important "Key Rule"
    A pipe that accepts a **base concept** will also accept any concept that **refines** it. Refined concepts are substitutable for their parent — this is standard subtype compatibility.

```toml
[pipe.extract_text]
inputs = { document = "Document" }  # Accepts Document, Invoice, Contract, or any concept that refines Document
```

### Practical Example

```toml
[concept.Invoice]
refines = "Document"

[concept.Contract]
refines = "Document"

# This pipe accepts Document and any concept that refines it (Invoice, Contract, etc.)
[pipe.extract_from_document]
type = "PipeExtract"
inputs = { document = "Document" }
output = "Page[]"

# This pipe accepts Invoice (and any concept that refines Invoice)
[pipe.process_invoice]
type = "PipeLLM"
inputs = { invoice = "Invoice" }
output = "InvoiceData"
prompt = "Extract the invoice data:\n@invoice"

# This pipe accepts Contract (and any concept that refines Contract)
[pipe.process_contract]
type = "PipeLLM"
inputs = { contract = "Contract" }
output = "ContractData"
prompt = "Extract the contract data:\n@contract"
```

In this setup:

- `extract_from_document` accepts `Document`, `Invoice`, `Contract`, or any other concept that refines `Document`
- `process_invoice` accepts `Invoice` or any concept that refines `Invoice`
- `process_contract` accepts `Contract` or any concept that refines `Contract`

## Best Practices

### 1. Choose Meaningful Names

```toml
# ❌ Avoid generic or vague names
[concept.Document1]
refines = "Document"

# ✅ Use specific, descriptive names
[concept.Invoice]
refines = "Document"
```

### 2. Write Clear Descriptions

```toml
# ❌ Too vague
[concept.Invoice]
description = "A document"
refines = "Document"

# ✅ Clear and specific
[concept.Invoice]
description = "A commercial document issued by a seller to a buyer, detailing products or services provided and payment terms"
refines = "Document"
```

### 3. Don't Over-Refine

```toml
# ❌ Too specific, creates unnecessary complexity
[concept.SmallInvoice]
description = "An invoice under $100"
refines = "Document"

[concept.LargeInvoice]
description = "An invoice over $1000"
refines = "Document"

# ✅ Keep it general, handle specifics in processing logic
[concept.Invoice]
description = "A commercial invoice"
refines = "Document"
```

## When to Refine vs. When to Create New Concepts

### Refine When:

- ✅ Your concept is semantically a specific type of an existing concept
- ✅ The base concept's structure is sufficient for your needs
- ✅ You want to inherit existing validation and behavior
- ✅ You're building domain-specific methods with clear document/content types
- ✅ You need to create specialized versions of an existing concept

**Examples:**
```toml
[concept.Invoice]  # Clearly a type of Document
refines = "Document"

[concept.VIPCustomer]  # A specialized type of Customer
refines = "Customer"
```

### Create New Concept When:

- ✅ Your concept needs custom structure with multiple fields
- ✅ Your concept doesn't naturally fit any existing concept
- ✅ You need complex validation or computed properties


## Related Documentation

- [Define Your Concepts](define_your_concepts.md) - Introduction to concepts
- [Native Concepts](native-concepts.md) - Complete guide to native concepts
- [Inline Structures](inline-structures.md) - Add structure to concepts
- [Python StructuredContent Classes](python-classes.md) - Advanced customization
- [Intent Hints](intent-hints.md) - Non-normative presentation intent, inherited along the refinement chain
- [Packages](../packages.md) - Package system, dependencies, and cross-package references

