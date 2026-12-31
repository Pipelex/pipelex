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

A field's concept is read in the namespace of the concept declaring the field, so a structure inherited along `refines` from another domain, or a dependency package's structured concept, keeps the formats of the concept its author meant, even where the consumer declares a concept of the same name. A dependency package's lists are checked when it loads, as the main method's are, and a refusal names the package's own file; a field typed by a dependency's file concept is judged by the native that concept refines.

A [contract-only signature](../pipes/signature-pipes.md) may list `file_formats` on its slots. The pipe implementing it may narrow a slot's list, never widen it, and a slot it leaves unlisted takes the signature's list. An implementation listing a format its signature leaves out is refused as `method.signature_mismatch`, and so are two signatures of one pipe listing different formats for the same slot. A signature listing no formats for a slot does not lift another signature's list: the implementation answers to every signature of its pipe, in whatever order the files load.

A step naming the format of the file it writes is held to its output's effective list: `PipeImgGen`'s `output_format`, `PipeSpeechGen`'s `output_format` (`ogg_opus` writing `ogg`) and `PipeDocGen`'s `format` must be in it, and a `PipeDocGen` filling a `template_input` must write a format that input's list holds.

## Refusals

Every refusal is `method.contract_fact_invalid` with `fact = "file_formats"` and one of these reasons:

- `malformed`: the list is not a non-empty array of distinct tokens the standard defines, written in lower case.
- `inapplicable`: the site holds no file (a text concept, a text field, a list field), or a token is of a class the site does not take, such as `mp3` on an image.
- `contradictory`: the list widens the one it replaces, or a step names a format its output's list leaves out, located at the step's format key (`pipe.<code>.output_format`, `pipe.<code>.format`).
- `not_value_slot`: another contract fact, or `choices`, written on a slot holding a file.

Each pipe signature's list is judged as its author wrote it, against its slot's concept, and located in the signature's file, so a signature listing `pdf` on an `Image` slot is refused even beside an implementation that narrows the list to `png`.

## At run time

A file is checked against its site's effective list when its bytes are first read. The type it is judged on is, in order:

1. the type the read learns, when it is usable: a data URL's own type, or the `Content-Type` an http(s) address answers with (`application/octet-stream`, and S3's `binary/octet-stream`, are not usable, and a data URL whose header says only `application/octet-stream` keeps the type its value declares, so a CSV given that way with `text/csv` declared and no file name stays a CSV);
2. what the file's bytes identify; a bare zip stays a zip unless an Office type, declared or named, narrows it, so a zip named `report.pdf` is not a PDF;
3. the type the value declares;
4. the type the storage provider recorded for a stored file, which whoever stored it wrote from a declaration: the engine records a produced file under the type its producer declared, so a recorded type never outranks the bytes, and JPEG bytes stored as `image/png` are a `jpeg` (S3's `binary/octet-stream`, for an object stored with no type, is not usable);
5. the type the file's name implies by its extension, such as `text/markdown` for `notes.md`, the name being the one the value carries or, for a stored or local file, the one it is stored under;
6. else unknown, which is in no format.

The standard's precedence names the read, the bytes and the declaration, and says nothing of the file's name. A text file, a Markdown note, a CSV table or an SVG drawing, has bytes that identify nothing, so given with no declared type it would be of unknown type and refused by every site listing its format: pipelex reads the name's extension as the last resort, which decides only when the read, the bytes and the declarations all leave the type unknown. So a Markdown note uploaded as `text/plain` is the Markdown its value declares, and, when its value declares nothing, the plain text its uploader declared. A file the runtime has not read is never refused on its declared type alone.

- An input the run's setup reads (a data URL, a local path, a file in storage) is refused before the run as `input.invalid`, with `field` the dotted path to the file's `mime_type`: `mime_type` for the input itself and each file of a plural input, `contract.mime_type` for a file in a field named `contract`. It is judged against its entry slot and against the slot of every step certain to run that receives it, a step of a sequence or a batch's item included, so a step taking fewer formats than the entry refuses the file before the run, the message naming the step. A step in a batch is judged at setup only when every list it iterates over holds an item along the file's own path: over an empty list no branch runs, and a file every branch would share reaches none of them. In a nested batch this is judged per file, so in a batch over `cases` running an inner batch over each case's `notes`, a case whose own `notes` is empty is not judged against the inner step, whatever the other cases hold; where two batches iterate over the same list, the step judges its slot when it runs instead. A step reached both inside a batch and outside one is judged as the one outside, which runs whatever the lists hold. A local file the setup cannot read is refused there by a site with formats, as the step would refuse it.
- The type the setup's read decided is the one the file is judged on for the rest of the run: it is recorded in the run's metadata, by the file's URL as the run carries it, and a step receiving the file reuses it rather than read it again. So relocating a data URL to storage, which keeps only its bytes, never reverses the setup's verdict, and a host runtime running the step in another process judges it the same way.
- A step the setup does not judge, one reached through a condition, one that may be skipped, or one receiving a file another step produced, judges the files its slots receive when it runs, on the setup's recorded type for a file the caller gave and on its first bytes otherwise. A file the caller gave in none of the formats fails it as `input.invalid`, with the same `field`; a file an earlier step produced fails it as `pipe.output_invalid`, naming the receiving step as `pipe`, the concept the file was produced as as `output_concept` and the path to its `mime_type` in `fields`, since only the method can fix it. A run with no setup, such as a pipe run directly, takes every file for the caller's.
- An HTTP(S) input is not fetched at setup. It is judged when the runtime fetches it, for the table reader, an extractor, a document converter, a prompt that inlines the file or the [local copies of a `PipeFunc`'s input files](../pipes/pipe-operators/PipeFunc.md#opening-the-file-of-an-input), on the response's `Content-Type`, else its first bytes, before anything parses it, against the slots of the fetching step and of every pipe enclosing it; a file in none of their formats fails the step as `input.invalid`, or as `pipe.output_invalid` when an earlier step produced the address. An address handed to a model provider unread is never fetched by the runtime, so it is never judged. What a file is held to is data that each pipe adds to the metadata of its job, so it goes wherever the job does: a local run judges every file it fetches, and so does a process reading the input files of a `PipeFunc` call on a sandbox's behalf. A host runtime whose other leaves fetch in a process of their own receives the same data with each of them and judges the file there once it applies it, as [the constraints a call carries](../../under-the-hood/distributed-content-generation.md#a-fetched-file-is-held-to-the-slots-that-receive-it) describes; on one that does not apply it, a file fetched that way is not judged against `file_formats`.
- A file an operator produces is checked once the step has named it against its output's effective list, a `Dynamic` output's being those of the concept the step resolved, and a file in none of the formats, of a type still unknown, or whose read failed (a stored object that is not there, a local file that cannot be opened, a data URL whose payload does not decode), fails the step as `pipe.output_invalid`, with `fields` holding the same path. A file a produced value names by an http(s) address is judged too, since nothing else reads it before it leaves the step: its head alone is fetched, through the same guard against private and internal destinations as every fetch, and judged on the `Content-Type` it answers with, else its bytes; an address that cannot be fetched fails the step as a file whose read failed. A dry run is the one path on which a produced file is not verified.
- Only a file's first bytes are read, under the run's read scope: a stored file or a local path the scope refuses fails the step as `security.method_url_refused` before anything is read. On a hosted runtime the read runs in the content generator's `read_file_heads` leaf, as every other read of storage does.
- A dry run's setup judges the real inputs it is given, as a live run's does, but its steps judge nothing when they run: a dry run's produced files are mocks standing in for what the step would write, such as a blank PDF for every `PipeDocGen` whatever its `format`, which a check would judge in place of the method. What a method states about its files is checked when it loads.

## Where it surfaces

The [input-form descriptor](../../under-the-hood/input-form-descriptor.md) and the output-form descriptor state each file node's effective `file_formats`, in declared order, and the run's graph carries a concept's effective list in its `concept_registry` entry and each field's in its `fields` map. `file_formats` is not projected into an input's JSON Schema. A method stating no list keeps its crate fingerprint.

## Related Documentation

- [Refining Concepts](refining-concepts.md) - How a list is inherited along a refinement chain
- [Designing Pipelines](../pipes/index.md#understanding-the-pipe-contract) - The expanded input slot form
