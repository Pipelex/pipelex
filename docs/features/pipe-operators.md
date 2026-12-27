---
title: "Pipe Operators Overview"
description: "Pipe operators are the building blocks of Pipelex methods: PipeLLM, PipeStructure, PipeExtract, PipeImgGen, PipeSearch, PipeJudge, PipeTranscribe, PipeSpeechGen, PipeCompose, PipeDocGen, and PipeFunc — each handling a specific type of AI processing."
---

# Pipe Operators

The workers that perform the actual processing in your pipelines.

## Overview

Pipe operators are the building blocks of Pipelex methods. Each operator performs a specific type of work: calling an LLM, structuring text or a spreadsheet into typed data, extracting text from documents, generating images, searching the web, judging, transcribing recordings, speaking text, composing data, generating a document file, or running custom code. Operators declare their input and output concepts, and the runtime validates type compatibility at definition time.

## PipeLLM

The core operator for LLM interaction. Supports text generation, structured output generation (two-step or direct JSON), vision (images and PDFs in prompts via `@variable` syntax), system prompts, and model presets. Works with any supported LLM provider.

See [PipeLLM reference](../building-methods/pipes/pipe-operators/PipeLLM.md).

## PipeStructure

Turns a single input into structured, typed data, in one of two ways that the input's concept decides. From a `Text`-compatible input, a single LLM call produces a typed object (or list of objects) matching the output concept: use it when the text comes from elsewhere — a PDF extraction, a search result, or an upstream step — and you need typed JSON. From a `Document`-compatible input, it reads one table of a spreadsheet, an Excel workbook or a CSV file, into a list of typed records, and calls no model.

See [PipeStructure reference](../building-methods/pipes/pipe-operators/PipeStructure.md).

## PipeExtract

OCR and document extraction from PDFs and images. Supports multiple providers (pypdfium2, Mistral OCR, docling, and Linkup Fetch for web pages), page rendering, embedded image extraction, and layout analysis. Swap providers by changing configuration, no code changes needed.

See [PipeExtract reference](../building-methods/pipes/pipe-operators/PipeExtract.md).

## PipeImgGen

Text-to-image and image-to-image generation using models like FLUX, GPT Image, Nano Banana, and others. Outputs are stored locally or in cloud storage with configurable URL signing.

See [PipeImgGen reference](../building-methods/pipes/pipe-operators/PipeImgGen.md).

## PipeSearch

Web search with structured results and source citations. Powered by Linkup, results come back as typed SearchResult concepts ready for downstream processing.

See [PipeSearch reference](../building-methods/pipes/pipe-operators/PipeSearch.md).

## PipeJudge

A closed question asked of a judgment model about the evidence the step's prompt renders: yes or no, one option out of a set, or a level on a scale. The verdict comes back as a typed `YesNo`, `Choice` or `Rating` carrying the probabilities the model measured, ready to route a `PipeCondition` or gate a step on a threshold. A step may also ask several such questions about the same evidence in one request, and fill a structure with one verdict per question.

See [PipeJudge reference](../building-methods/pipes/pipe-operators/PipeJudge.md).

## PipeTranscribe

Turns a recording, an `Audio`, into a `Transcript` with its segments, their times and, when asked, who speaks each one, or into the `Text` of its words, with a transcription model brought by an inference backend plugin. A step may name the language spoken and the names and terms the recording is expected to hold.

See [PipeTranscribe reference](../building-methods/pipes/pipe-operators/PipeTranscribe.md).

## PipeSpeechGen

Speaks a text rendered from the step's inputs with a speech generation model, and produces the `Audio` of the speech, in the voice, at the pace and in the file format the step asks for.

See [PipeSpeechGen reference](../building-methods/pipes/pipe-operators/PipeSpeechGen.md).

## PipeCompose

Deterministic object construction without an LLM. Compose outputs from working memory variables, fixed values, Jinja2 templates, and nested structures. Ideal for aggregating results from previous steps or building inputs for downstream pipes.

See [PipeCompose reference](../building-methods/pipes/pipe-operators/PipeCompose.md).

## PipeDocGen

Turns a method's result into a document file without an AI model: a PDF and, with the Pipelex document generation plugin, an Excel workbook, a Word document or a PowerPoint deck. A document engine lays out what the step's inputs already hold, or fills a template with it, and the step outputs a `Document`.

See [PipeDocGen reference](../building-methods/pipes/pipe-operators/PipeDocGen.md).

## PipeFunc

Execute custom Python functions within pipelines. A step names its function by its import path in the method's folder, the function carries the `@pipe_func()` marker, and it receives the current working memory as its input. Locally, and on a deployment whose sandbox hands files over, it can also open the files of the step's inputs, such as an Excel workbook. Use PipeFunc when you need logic that goes beyond what declarative operators provide.

See [PipeFunc reference](../building-methods/pipes/pipe-operators/PipeFunc.md).
