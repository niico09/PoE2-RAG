# Patch-notes snapshots from the poe2db reproduction

From 1.0.0 onward, the official patch-notes body is served by an auth-gated
`pathofexile2.com` single-page application rather than as static HTML or public JSON. The Early
Access forum thread is only a redirect to that post. A local snapshot therefore has two different
provenance facts to record:

- `url` is the real official post and is the provenance used for citations.
- `retrieved_via` records where the transcribed text was actually read: the poe2db reproduction,
  normally identified by its full page URL. Keeping this separate prevents an official citation URL
  from implying that the body was downloaded directly from the official SPA.

The script performs no network access. Save the poe2db page as HTML first, then run the script on
that file.

## Command

```bash
uv run python scripts/transcribe_patch_notes.py \
  /tmp/poe2db-version-1.0.0.html \
  --output data/raw/patch_notes/poe2-1.0.0-official.html \
  --url https://pathofexile2.com/community/post/683 \
  --retrieved-via https://poe2db.tw/us/Version_1.0.0 \
  --captured-at 2026-12-10T17:54:59+00:00
```

The positional argument is the saved mirror page. `--output` and `--url` are required. The script
writes the snapshot and a second file named `<output>.meta.json`. It creates the output directory if
necessary.

`--captured-at` accepts an ISO 8601 datetime and requires a timezone. If it is omitted, the capture
time is the current time in UTC. Repeating a run with the same input and arguments, including an
explicit `--captured-at`, produces byte-identical HTML and sidecar files.

`--retrieved-via` defaults to `poe2db.tw reproduction (saved local HTML)`. Prefer the full mirror
page URL as in the example, especially for later patches: the generic default describes the route
but does not identify a particular mirror capture.

The input contract is deliberately small and explicit:

- the notes are in the first `div.content`;
- the page has a non-empty `h1` containing the patch-notes title;
- if the page links to the original `/forum/view-thread/<id>` or `/forum/post-reply/<id>` thread,
  that link is retained in the generated post metadata.

A missing content root, an unreadable input, an invalid or timezone-free capture time, and output
I/O failures produce one `error:` line on stderr, no traceback, and exit code 1. Command-line syntax
errors, such as missing required arguments, are argparse usage errors with exit code 2.

## What is copied and what is normalized

The contents of the source `div.content` are copied as HTML. Paragraphs, headings, inline markup,
ordered lists, unordered lists, and list items nested inside other list items retain their document
structure. In particular, the script never calls `get_text()` on a list item: flattening the item
would merge its nested changes into one oversized bullet and lose the structure that
`PatchNotesParser` needs to render separate lines.

Normalization is limited to the following operations:

1. Tracker-added `(NEW)` diff markers and adjacent preceding whitespace are removed from text nodes.
   These markers describe the mirror's diff view, not the official note text.
2. The source title is whitespace-collapsed and placed in `title`, `og:title`, and
   `h1.topBar`.
3. The copied body is wrapped in the forum news layout
   `tr.newsPost > td > div.content`. Mirror navigation and other markup outside the content root
   are not copied. BeautifulSoup serializes the retained DOM as UTF-8 HTML; the normalization is
   structural serialization, not a rewrite or summary of the notes.

No note wording, numeric ranges, or list hierarchy is intentionally rewritten. The result is a
transcription of the mirror text, not an independent capture of the official response body.

## Sidecar and ingestion

The sidecar contains:

| Field | Meaning |
| --- | --- |
| `captured_at` | Capture datetime in ISO 8601 form, always with a timezone |
| `url` | Official post URL supplied with `--url` |
| `retrieved_via` | Mirror route supplied with `--retrieved-via` or its default |
| `sha256` | Lowercase SHA-256 hex digest of the exact UTF-8 snapshot bytes |
| `transcription` | Short statement of the mirror route and `(NEW)` normalization |

The digest follows the same convention as the repository's HTTP cache sidecars. It describes the
normalized snapshot, not the original mirror file.

Ingest the resulting local path through the normal command:

```bash
uv run poe2-rag ingest patch-notes data/raw/patch_notes/poe2-1.0.0-official.html
```

The snapshot procedure does not authenticate to the official SPA, compare the mirror against an
official static response, or establish that the mirror is complete. Review the transcription before
ingesting it, keep the official and mirror URLs distinct, and recapture both artifacts when the
source changes.
