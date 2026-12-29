---
description: "Configure how Pipelex fetches the documents and images a method points at — the SSRF guard that refuses private destinations, the cap on how many bytes a download reads, the longest it may take, and when a self-hosted deployment changes them."
---

# Network Configuration

Configuration section: `[runtime.network]`

## Overview

A method's values can carry `http://` and `https://` URLs: an image input, a PDF to extract, a document a model reads, a file an image-generation provider hands back. When a model or an extractor needs the bytes rather than the link, Pipelex downloads them itself, following redirects. Since a method, a model's structured output or a function can produce any URL, the download is guarded: Pipelex refuses to connect to any destination that is not a public internet address, it refuses to read more than a set number of bytes from any of them, and it stops a download that takes longer than a set time.

```toml
[runtime.network]
is_fetch_ssrf_guard_enabled = true
max_fetch_bytes = 100_000_000
fetch_timeout_seconds = 300.0
max_run_url_text_bytes = 500_000_000
max_prompt_media_bytes = 500_000_000
name_resolution_threads = 32
name_resolution_threads_per_run = 8
callback_name_resolution_threads = 8
name_resolution_timeout_seconds = 10.0
```

The values above are the defaults.

## What the guard refuses

With `is_fetch_ssrf_guard_enabled = true`, every download of a value's URL is checked when the connection opens, on the first request and on every redirect hop to a new host. The host is resolved, and the connection is refused when the name is `localhost` or a cloud metadata alias, or when any address it resolves to is not globally routable: private networks (`10.0.0.0/8`, `172.16.0.0/12`, `192.168.0.0/16`), loopback, link-local (including the `169.254.169.254` metadata endpoint), carrier-grade NAT, multicast, reserved and unspecified addresses, in IPv4 and IPv6. Pipelex then connects to the address it checked, so a DNS record that changes between the check and the connection cannot slip through.

A refusal raises `SsrfBlockedError`, with the code `security.input_url_refused`, and fails the pipe that needed the bytes. It is not treated as a failed download: where Pipelex would otherwise keep a generated image's remote URL after a download error, a refused URL fails the pipe instead. The error message names neither the host that was requested, which is part of the run's data or of the caller's callback URL, nor the address it resolved to.

A URL passed to a provider as a URL, for a model that fetches images itself, is not downloaded by Pipelex and is not checked by this guard.

## When to turn it off

Keep the guard on unless your deployment needs one of these:

- **Documents on a private network.** A self-hosted deployment inside a company network may exist precisely to read documents from an intranet host, which resolves to a private address.
- **An image-generation server on your own machine or network.** A self-hosted model server that answers with a link to the image on `localhost` or a private address has that link refused when Pipelex downloads the image, which it does while `[runtime.storage] is_fetch_remote_content_enabled` is on.
- **Egress through an HTTP proxy.** The guard connects directly and ignores `HTTP_PROXY`, `HTTPS_PROXY` and `ALL_PROXY`: through a proxy, the proxy makes the connection, and the guard would only ever see the proxy's own address. If a proxy is your only way out, remote downloads fail until the guard is off.

Turning it off restores a plain HTTP client, which honours the proxy variables and follows redirects without checking where they lead:

```toml
[runtime.network]
is_fetch_ssrf_guard_enabled = false
```

Do not turn it off on a server that runs methods from people you do not trust with your network.

## How much a download reads

`max_fetch_bytes` is the most bytes Pipelex reads from any URL it downloads, 100 MB by default. It must be at least 1, and there is no setting that turns the cap off. Whoever chooses the URL also chooses how large the file behind it is, so without a cap a single URL serving several gigabytes, or a small compressed body that expands to that size, could exhaust the memory of the process running the method, and every run that process was serving would fail with it.

The download is read as a stream. Pipelex follows redirects itself and closes each redirect's response without reading its body, so only the body of the final response is ever read, and that body is checked twice:

1. **The declared size.** When the response is not compressed and its `Content-Length` already passes the cap, the download is refused before any of the body is read. A compressed response's `Content-Length` is its compressed size, which says nothing certain about the size it decodes to, so it is held to the compressed bound described below instead, and one that declares more than that bound is refused unread too. A missing `Content-Length`, or one that is not a number, skips this check.
2. **The bytes actually read.** As the body arrives, Pipelex counts the bytes it has received and stops reading as soon as they pass the cap. A compressed body is counted after decompression, and the decompression itself is bounded: each step is asked for no more than the bytes the cap still allows, so a `gzip` body that is small on the wire but enormous once decoded is refused one byte past the cap, without ever being expanded in memory. The compressed bytes are bounded too: a compressed body may not pass the cap by more than 64 KiB on the wire, the compressed bound, so a body that keeps arriving without decoding to anything, such as empty compressed blocks or an endless `gzip` header, is refused rather than read for as long as the server keeps sending. No real compressed body comes near that margin, since data that cannot be compressed grows by only a few bytes per 64 KiB.

Pipelex asks for `gzip` and `deflate` only, and reads a body in one of those codings or in none. A response in any other content coding, such as `br` or `zstd`, or with several codings stacked on one another, is refused before its body is read with `input.file_unreadable`, whose reason says the server answered in a content encoding the runtime does not read. A compressed body that does not decode is refused the same way, and so is one that stops before its compressed stream ends, as when the connection closes mid-body, or that carries anything after the end of a `deflate` stream. A `gzip` body may hold several members one after another, which are read in turn under the same cap, as the `gzip` format allows, and NUL bytes after a member are skipped as padding, as Python's own `gzip` module skips them, though they still count toward the compressed bound. A `deflate` body may be zlib-wrapped or raw, since servers send both under that name: Pipelex reads it as zlib-wrapped and, when that fails before any output, reads every byte received so far again as raw deflate, so the outcome does not depend on how the network split the body. An empty body labelled as compressed reads as empty.

A refusal raises `RemoteFileTooLargeError` and fails the pipe that needed the bytes, with the code `input.too_large`, whose `unit` is `bytes` and whose `limit` and `size` are counted in the bytes of the bound that fired, which the error records as its `bound`. For the decoded bound, `limit` is the cap and `size` the declared length or the number of decoded bytes read when the read stopped; for the compressed bound, `limit` is the compressed bound, the cap plus 64 KiB, and `size` the compressed length declared or received, and the message says the body is compressed. The error is not retried, since the same URL would serve the same file. Its message names those two numbers and never the URL. A file an image-generation provider pointed at is the provider's answer rather than the caller's input, so a refusal there is coded `provider.response_invalid`, and where Pipelex would otherwise keep a generated image's remote URL after a failed download, it keeps the URL here too rather than storing a very large object.

The same cap bounds a file that is not downloaded, where a step reads it whole: a table read from a stored or local file, a stored value read back as a text, a `PipeDocGen` template input, a file a document engine reads as it prints, other than one of its method tree, a stored PDF the built-in extraction or the page views read, a stored or local file sent to Mistral OCR, a local file run setup copies to storage, and a file handed to a `PipeFunc`'s function running in the same process. A stored file is sized by its storage provider, a local file by the file system and a data URL by the length of its text, each before any of it is read, and one past the cap fails the step with `input.too_large`, naming the input, the `limit` and the `size`, with the `unit` `bytes`. A local path is read only when it names a regular file, or a link to one: a directory, a device or a named pipe is refused as a file that cannot be read.

A step with a limit of its own downloads under the smaller of that limit and `max_fetch_bytes`: a step's limit can tighten the cap, never loosen it. The conversion of an Office file to PDF downloads a source at a URL under the smaller of its `max_source_bytes`, described in [Document conversion](document-conversion-config.md), and `max_fetch_bytes`, and reports a source past it as a conversion that is too large, naming the limit that applied and, in its message and in the advice a local run prints, the setting that set it.

A host that runs Pipelex as a library can also hold the download of one URL to fewer bytes than the cap, for the steps it runs in a block: see [A host can bound one download](../../under-the-hood/distributed-content-generation.md#a-host-can-bound-one-download).

Raise the cap on a self-hosted deployment whose methods read larger files from sources you trust:

```toml
[runtime.network]
max_fetch_bytes = 500_000_000
```

Every download holds its whole body in memory, and most are then encoded once more to be sent to a model, so leave the process room for several downloads of that size at once.

## How long a download may take

`fetch_timeout_seconds` is the longest one download may take as a whole, 300 seconds by default: resolving the host's name, connecting, following every redirect and reading the body, all together. It must be greater than 0. Each of these steps also has a timeout of its own, and so has each wait for the next piece of the body, but none of those bounds the whole. When the deadline passes, Pipelex ends the request and closes its connection.

The default leaves room for a large file on a slow link: a 100 MB file, the default `max_fetch_bytes`, arrives in time at about 2.7 Mbit/s, and a 30 MB PDF at about 0.8 Mbit/s. A download past it raises `RemoteFileFetchError` and fails the pipe that needed the bytes with the code `input.file_unreadable`, whose reason says the download did not finish within that many seconds. It is not retried, since the same file over the same link would take as long. Reading only the first bytes of a file, to judge its format, is held to the same deadline.

Raise it on a self-hosted deployment whose methods read large files over slow links, and with it when you raise `max_fetch_bytes`:

```toml
[runtime.network]
fetch_timeout_seconds = 900.0
```

## How much text a run loads from URLs

A `Text`, `Markdown`, `Html` or `JSON` value can be given as a URL, read when a step first reads it and then kept for the rest of the run. Each such text is read under `max_fetch_bytes`, and all the texts one run loads are held together to `max_run_url_text_bytes`, 500 MB by default, so that a list naming many URLs, or one URL many times, cannot make a single run hold more text than the deployment allows. It must be at least 1.

Each URL is read once for the run: the run keeps the text it read and shares it with every value, step and batch branch that names the URL, so a list naming one URL five times, or a hundred batch branches reading one large text, read it once and count it once. A `JSON` value also keeps the object it parses from that text, a tree of its own, so each `JSON` value that parses a URL's text counts the text's bytes once more, before it parses: five `JSON` values naming one URL count its text six times. The texts the run keeps are the ones the total counts, so they never pass it, and they are dropped when the run ends. The run's pipes, the branches of its batches running at once and its delivery share the one total. A read reserves what it may load before it starts, the smaller of `max_fetch_bytes` and what the run has left, and settles to what it loaded, so reads running at the same time never hold more than the total between them; a read that would get less once those in flight settle waits for them rather than reading under a smaller limit. A read nobody waits for any more, its run cancelled, is cancelled too. A text that would pass it fails the step with `input.too_large`, naming the input, whose `limit` is `max_run_url_text_bytes` and whose `size` is at least what the run would hold with it, in bytes; its advice names this setting. The total is kept in the process that runs the step, so where a run's steps run as activities on separate workers, each step's loads have a total of their own.

Raise it on a self-hosted deployment whose methods read many large texts by URL, leaving the process room for several runs that size at once:

```toml
[runtime.network]
max_run_url_text_bytes = 2_000_000_000
```

## How much one model call loads of its images and documents

A model that does not read a prompt's image or document by its link, and every model for a file held in storage or on the local disk, is sent the file inline: Pipelex loads it and encodes it for the request. The files one inference call loads this way, its images and its documents together, are held to `max_prompt_media_bytes`, 500 MB by default, so that a prompt naming many large files cannot make a single call hold more than the deployment allows. It must be at least 1.

The files are read a few at a time, on every backend, and each one's bytes are counted once it is read. Each read reserves, before it starts, the smaller of `max_fetch_bytes` and what the total has left, and reads under it, so a file past it is refused by its size, as far as its storage or its server tells it, rather than read whole; the reads running at the same time never hold more than the total between them, and a read that would get less once those in flight settle waits for them. A file past `max_fetch_bytes`, whether at an http(s) link, in storage or on the local disk, is refused as a fetch past it is. As soon as the call's files pass the total, the call fails with `input.too_large`, naming the input of the file that passed it, whose `limit` is `max_prompt_media_bytes` and whose `size` is what the call had loaded with that file, in bytes; its advice names this setting, and the files still to read are never read. A file the prompt already holds as base64 or bytes, or one a model is sent by its link, is not loaded by the call and does not count. The total bounds one call: each step's calls, and each call a run makes, count on a total of their own, and a call's files are dropped once its request is sent.

Raise it on a self-hosted deployment whose prompts carry many large files, leaving the process room for several calls that size at once:

```toml
[runtime.network]
max_prompt_media_bytes = 2_000_000_000
```

## How host names are resolved

Every outbound connection to a URL the runtime did not choose, a download of a value's URL as well as a webhook delivery, resolves its host name on a thread pool of its own, `name_resolution_threads` threads, rather than on the threads the process shares for storage reads and other work done off its event loop. The operating system's resolver cannot be interrupted once it starts, so a name whose name servers are slow to answer holds its thread until the resolver gives up; on its own pool, it holds one of these threads and nothing else waits on it. The pool takes the thread count of the configuration loaded when it resolves, so a process that resolved a name before loading its configuration, or that loads another, resizes it then, and a process forked from one that had resolved names makes its own.

One run holds at most `name_resolution_threads_per_run` of these threads at a time, 8 by default, so that a run whose names are slow to resolve leaves the others to every other run. A thread counts against its run until the resolver really returns, even when the request that asked for the name has given up. The run's further names wait for one of its own threads, in turn, and a name still waiting when its request's time to resolve it runs out fails as a connection timeout, so a run that fetches from many slow hosts at once may need a larger share. Requests of one run that name the same host at the same time share one resolution. Keep this setting well below `name_resolution_threads`, so that other runs always have threads left. The run is the one the process's log records name, by `pipeline_run_id` and `request_id` together, since two callers may choose the same run id; work done for an API request before its run has an id is counted against the request, and work outside both, such as a script's own download, shares one count.

The limit applies per run, in each process. The runtime knows runs and not customers, so a deployment that serves several customers limits in front of it how many runs each has going at once, and sizes `name_resolution_threads` for the runs a process serves together.

The deployment's own webhooks, such as the API server's completion callback, resolve their host names on `callback_name_resolution_threads` threads apart, 8 by default, so that the end of a run is notified however many runs wait on slow names, and runs that end at the same time share the resolution of its host. A webhook a run's caller registered resolves on the runs' threads and counts against its run.

Each resolution is given at most `name_resolution_timeout_seconds`, a wait for a free resolver thread included, or less when the request's own connect timeout is shorter. A resolution that runs out of time fails the request as a connection timeout, and one still waiting for a thread is dropped without taking one. Raise the thread counts on a deployment that makes many outbound requests at once.

## What the switch does not cover

- **Webhook delivery** is always guarded, whatever this switch says: a run's callback URL on a private address is refused. A webhook's answer is judged by its status alone, and its body is never read.
- **Local paths and storage keys** (`pipelex-storage://`) are not network fetches; what a run may read from them is governed by the run's read scope, described in [Distributed content generation](../../under-the-hood/distributed-content-generation.md#what-a-leaf-may-read-the-read-scope).
