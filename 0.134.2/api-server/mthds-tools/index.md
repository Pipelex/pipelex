# MTHDS Tools

The MTHDS Tools endpoints expose lightweight editor tooling for a single `.mthds`
file. They are Pipelex API extensions, not MTHDS Protocol routes.

## Lint

**Endpoint:** `POST /v1/lint`

`/lint` checks one `.mthds` file with `pipelex-tools-py`. It validates fully
offline against the embedded official MTHDS schema; the request path does not
fetch schemas or read local catalog files.

### Request

- `content` (string, required): one `.mthds` file's contents
- `source` (string | null, optional): logical filename reserved for diagnostic
  locators; accepted for parity with `pipelex-tools-py`

```json
{
  "content": "domain = \"hello\"\nmain_pipe = \"echo\"\n",
  "source": "hello.mthds"
}
```

### Response

`/lint` is a diagnostic endpoint: malformed `.mthds` content returns HTTP 200
with diagnostics in the body. Request-shape problems, such as missing `content`
or a file over the configured per-file limit, return RFC 9457 problem responses.

```json
{
  "diagnostics": [
    {
      "kind": "syntax",
      "severity": "error",
      "message": "expected value",
      "location": null,
      "range": {
        "start_offset": 6,
        "end_offset": 6,
        "start_line": 1,
        "start_col": 7,
        "end_line": 1,
        "end_col": 7
      }
    }
  ]
}
```

An empty `diagnostics` array means the file is clean.

## Format

**Endpoint:** `POST /v1/format`

`/format` formats one `.mthds` file with the canonical formatter from
`pipelex-tools-py`.

### Request

- `content` (string, required): one `.mthds` file's contents
- `options` (object | null, optional): formatter options passed through to
  `pipelex-tools-py`, such as `column_width`. `indent_string` holds at most 16
  spaces or tabs; any other value is a `422` `request.invalid` naming `options`

```json
{
  "content": "a=1",
  "options": { "column_width": 120 }
}
```

### Response

Syntax errors return HTTP 200 with the original content unchanged and diagnostics
describing the blocking issue. Malformed formatter options, such as a non-numeric
`column_width`, are caller input errors and return RFC 9457 422 responses. A
formatted file larger than `MAX_FORMATTED_MTHDS_KIB` (eight times the file limit
by default, see [Configuration](configuration.md)) is a `413` `request.too_large`.
The formatter stops building the file as soon as it passes that
limit, so the problem's `size` is the least the file would have reached: one byte
past the limit. Content with a syntax error, answered unchanged, is held to the
same limit, and its refusal gives its exact size.

```json
{
  "formatted": "a = 1\n",
  "changed": true,
  "diagnostics": []
}
```

`changed` is `true` when `formatted` differs from `content`.

## Limits

Both routes read one `.mthds` file of at most `MAX_MTHDS_FILE_KIB` (1 MiB by default), and their request body is bounded to fit one: six times that limit plus 64 KiB, room for a file at the limit written with every byte escaped. A larger body is a `413` `request.too_large`, answered before the body is parsed. Content that nests its arrays, inline tables or key segments more than 128 levels deep is answered like any other syntax error: a `200` with a `syntax` diagnostic saying the nesting is too deep, and, on `/format`, the content unchanged. See [Configuration](configuration.md) for the variables.

Each server process lints and formats in a small pool of worker threads, and a call that finds every thread busy waits for one. At most `MAX_WAITING_MTHDS_TOOL_CALLS` calls (64 by default) wait at once in a process; a call past them is answered with a `503` `runtime.unavailable`, which the caller may send again after a while. The bound is per process because each process runs its own threads, so a deployment running several worker processes admits that many waiting calls in each.
