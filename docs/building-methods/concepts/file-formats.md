# File Formats

A concept holding a file, a structure field holding one, or an input slot holding one can list the formats its file may be, with `file_formats`. It is part of the MTHDS standard (spec: "File Formats" in `mthds-format.md`). A form reads it to say which files it takes, the runtime checks a file against it once it reads the file's bytes, and validation holds a step that names the format of the file it writes to it.

```toml
[concept.Lease]
description  = "A residential lease"
refines      = "Document"
file_formats = ["pdf", "docx"]

[concept.ScannedLease]
description  = "A lease a landlord scanned"
refines      = "Lease"
file_formats = ["pdf"]

[pipe.read_lease]
type        = "PipeExtract"
description = "Read the lease's pages"
inputs      = { lease = { concept = "Lease", file_formats = ["pdf"] } }
output      = "Page[]"
```

## The formats

Each token names a format and the media types that are that format, letter case and parameters such as `; charset=utf-8` ignored.

| Class | Tokens |
|---|---|
| Document | `pdf`, `docx`, `xlsx`, `pptx`, `csv`, `txt`, `md`, `html` |
| Image | `png`, `jpeg`, `webp`, `gif`, `svg` |
| Audio | `mp3`, `wav`, `m4a`, `ogg` |

A document site takes the document and the image tokens, since a scan is a document given as a picture; an image site takes the image tokens and an audio site the audio tokens. `ogg` is a container: a media type naming a codec, such as `audio/opus`, names no format, although pipelex reads a declared `audio/opus` as `audio/ogg` to identify a recording.

## Where it goes and how it is inherited

`file_formats` sits on a concept refining `Document`, `Image` or `Audio` (directly or through other concepts), as its last member; on a structure field of type `concept` whose concept holds a file, right after `examples`; and on an input slot whose concept holds a file, right after `examples` too, applying to each file of a plural slot. A refinement with no list of its own inherits its base's list whole, and a field or a slot with no list takes its concept's. A list never widens the one it replaces: a refinement, a field or a slot listing a token its concept's effective list leaves out is refused.

A step naming the format of the file it writes is held to its output's effective list: `PipeImgGen`'s `output_format`, `PipeSpeechGen`'s `output_format` (`ogg_opus` writing `ogg`) and `PipeDocGen`'s `format` must be in it, and a `PipeDocGen` filling a `template_input` must write a format that input's list holds.

## Refusals

Every refusal is `method.contract_fact_invalid` with `fact = "file_formats"` and one of these reasons:

- `malformed`: the list is not a non-empty array of distinct tokens the standard defines, written in lower case.
- `inapplicable`: the site holds no file (a text concept, a text field, a list field), or a token is of a class the site does not take, such as `mp3` on an image.
- `contradictory`: the list widens the one it replaces, or a step names a format its output's list leaves out, located at the step's format key (`pipe.<code>.output_format`, `pipe.<code>.format`).
- `not_value_slot`: another contract fact, or `choices`, written on a slot holding a file.

## At run time

A file is checked against its site's effective list when its bytes are first read. The type it is judged on is, in order, the type the read learns (a data URL's own type, or what sniffing the bytes finds when that type is missing or `application/octet-stream`), then the type the value declares, else unknown, which is in no format. A file the runtime has not read is never refused on its declared type alone.

- An input the run's setup reads (a data URL, a local path, a file in storage) is refused before the run as `input.invalid`, with `field` the dotted path to the file's `mime_type`: `mime_type` for the input itself and each file of a plural input, `contract.mime_type` for a file in a field named `contract`. An HTTP(S) input is not fetched at setup, so it is not checked there.
- A file an operator produces whose output states a list is checked once the step has named it, and a file in none of the formats fails the step as `pipe.output_invalid`, with `fields` holding the same path.

## Where it surfaces

The [input-form descriptor](../../under-the-hood/input-form-descriptor.md) and the output-form descriptor state each file node's effective `file_formats`, in declared order, and the run's graph carries a concept's effective list in its `concept_registry` entry and each field's in its `fields` map. `file_formats` is not projected into an input's JSON Schema. A method stating no list keeps its crate fingerprint.

## Related Documentation

- [Refining Concepts](refining-concepts.md) - How a list is inherited along a refinement chain
- [Designing Pipelines](../pipes/index.md#understanding-the-pipe-contract) - The expanded input slot form
