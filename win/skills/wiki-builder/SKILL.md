---
name: wiki-builder
description: Build or refresh canonical wiki pages in the Local-RAG-Win vault. Use when the user runs /wiki-builder <topic>, asks to "build a wiki page", "synthesize my notes on X", or for `/wiki-builder update` (also used unattended by .rag/wiki_auto.py) to fold a batch of completed session notes into Resources/Wiki.
---

# wiki-builder

Synthesize clean, canonical **wiki pages** from the raw, scattered notes in the user's local vault
(Claude Code session imports, claude.ai chat exports, memories, project notes). Pages are markdown in
the vault's `Resources/Wiki/`, where the RAG sync re-indexes them like any other note.

## Paths

- Vault:  `~/ClaudeVault/Local-RAG-Win` by default (or wherever gRill's Settings → Local RAG points).
  When run from inside the vault (wiki_auto.py does), the current folder is the vault.
- Wiki:   `Resources/Wiki/` with `topics/` (projects, subjects) and `entities/` (people, orgs, tools).
  `_index.md` describes the wiki; `_log.md` is the update log (newest entry last).
- Search: the `search_vault` tool of the `local-rag-win` MCP server. If it's unavailable, use Grep/Glob
  over the vault.

## Page format

```
---
title: <Title>
type: topic | entity
layer: wiki
aliases: [<other names>]
tags: [wiki, ...]
sources:
  - "[[Imports/ClaudeCodeSessions/<project>/<session-id>]]"
  - "[[Projects/<note>]]"
updated: <YYYY-MM-DD>
---

## Summary
## Details          (### subsections: how it works, decisions, commands, gotchas, current status)
## Timeline         (- **YYYY-MM-DD:** what happened, linked to the source note)
## Open questions / contradictions
## Sources          (the source notes as [[links]], one line each on what they contributed)
```

- `sources` are vault-relative Obsidian links without `.md`. `.rag/wiki_status.py` compares their
  modification times with the page to report stale pages, so list every note you used.
- Link other wiki pages as `[[Resources/Wiki/topics/<page>|Name]]` / `[[Resources/Wiki/entities/<page>|Name]]`.
- Grounded only in the notes: never invent details. Mark inferences as such ("my inference; no session
  says so"). Keep the user's own conclusions over generic knowledge. Write dates as YYYY-MM-DD.
- File names: kebab-case, in `topics/` or `entities/`.

## Mode 1: `/wiki-builder <topic>` (build or refresh one page)

1. **Gather.** Call `search_vault` 3–6 times with varied queries (topic, synonyms, subtopics), k 8–12.
   Read the most relevant source notes in full.
2. **Find the page.** If a page for the topic exists (check titles and `aliases`), read it and refresh it
   in place: merge new facts, keep what's still true, move superseded facts to the Timeline, add sources.
   Otherwise create it.
3. **Write** it in the format above with `updated:` set to today.
4. **Log** an entry in `_log.md` (format below, heading `— build <topic>`).
5. **Tell the user** the page path, how many sources it used, and a one-line summary.

## Mode 2: `/wiki-builder update` (fold in a batch; used unattended by wiki_auto.py)

The batch is listed in `.rag/wiki_batch.md` (vault-relative paths of completed session / chat notes).

1. Read `.rag/wiki_batch.md`, then each listed note.
2. For each note decide:
   - **Update** existing pages it adds durable facts to (decisions, how something works, new status,
     locations, fixes, timeline events). Find them with `search_vault` and the pages' titles / aliases.
   - **Create** a page only when the note has substantial durable content and no page covers it.
     One short session usually isn't enough for a new page: record it as a candidate instead.
   - **Skip** notes with nothing durable (empty sessions, only `/exit`, trivial questions), with a reason.
3. Edit pages in place: add the note to `sources`, set `updated:` to today, add Timeline entries,
   resolve open questions the note answers.
4. Append one entry to `Resources/Wiki/_log.md`:
   ```
   ## YYYY-MM-DD HH:MM — update (N notes)
   - Updated: [[Resources/Wiki/topics/<page>|Name]] — from [[<source note>]]: what was added.
   - Created: [[...]] — ... (or: none)
   - Skipped: [[<source note>]] — reason (or: none)
   - Candidates: pages or follow-ups worth doing later, and anything left uncertain.
   ```
5. Finish with a short summary (pages updated / created / skipped).

Unattended runs: don't ask questions; there's no shell, so don't try to delete or move files (note it as
a candidate instead). Never edit or delete the raw source notes in `Imports/` or `Projects/`.
