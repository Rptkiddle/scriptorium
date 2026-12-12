# Scriptorium hub: implementation plan

**Status.** This is the plan the hub was built from, kept as a record. Tasks 0 to 9, 11, 12, 15 and 16 are built as described. The design has since changed in three places, and the spec (`README.md`) is the current description:

- Agents connect to an MCP endpoint on the server. The client on each member's machine (Task 10 and the client half of Task 12) is removed.
- Members log in through an OpenID Connect provider. API keys (part of Task 8) are removed.
- Exchange with a member's library is by .bib file and PDF upload. The Zotero plugin and the Zotero tools (Tasks 13 and 14) are removed.

Added outside this plan: collections, the admin menu, the worker's schedule, the notice kept by the server, personal links, the web page.

**Goal:** build the hub of the collaborative version: server, client and Zotero exchange, running on the departmental server for a small test group.

**Architecture:** a FastAPI server over PostgreSQL with pgvector, one job worker that fills the stores, and a FastMCP client on each member's machine that is the only thing talking to the server. See the drawing and Table 1 in the spec.

**Stack:** Docker Compose, Python ≥ 3.12, uv, FastAPI, Uvicorn, psycopg 3, PostgreSQL 17 + pgvector, sentence-transformers (Qwen3-Embedding-0.6B, 256 dims), GROBID 0.9.1, FastMCP, httpx, Typer, pytest.

**Spec:** `README.md` on this branch. Executors read both.

## Global constraints

- One tool, one server request, same inputs; names and addresses as in Table 1; addresses under `/v1`.
- No reply to a member ever names a member.
- Every setting lives in the server's settings file or the client's settings file; none in code.
- Deterministic work is a script or job with a run folder (`run.json`, `report.md`, `work/`).
- The server keeps no per-member results or sets.
- The client package never imports the server package and has no heavy dependencies.
- Vectors are `halfvec(256)`, cosine. Passages are 20–300 words; artefacts are stored without a vector.
- No personal values, keys or model vendor names in the repository.
- Tests need no network, no GPU and no Zotero: outside sources, the embedder, GROBID and the plugin are faked behind the interfaces named below.
- A task is committed only when the whole test suite passes.

## Review focus

Each line is pinned by a test in the task named.

1. The same publication arrives twice at once (surveillance and a member's lookup): one item results. Task 3.
2. A donated PDF is not the publication it claims to be: the job fails with a reason, the file is not kept, the member's progress shows it. Task 11.
3. The worker stops mid-job: on restart the job is waiting again and runs once. Task 5.
4. A client older than the server's API: every tool replies with one clear "update the client" message. Task 10.
5. Zotero closed or the plugin missing during add or donate: the tool says so and nothing is half-written. Task 14.

## Repository layout

```
server/   pyproject.toml, src/scriptorium_server/, tests/
client/   pyproject.toml, src/scriptorium_client/, tests/
scriptorium-bridge/
api/openapi.json     the contract: written by a server test, checked by a client test
README.md  PLAN.md  LICENSE  LICENSES/  CITATION.cff  docs/assets/
```

Server modules: `settings`, `db` (+ `schema.sql`), `items`, `identity`, `embedding`, `jobs`, `sources/{crossref,openalex,abstracts}`, `intake`, `tei`, `grobid`, `fulltext`, `retrieval`, `files`, `auth`, `api`, `admin`, `backup`.
Client modules: `settings`, `http`, `results`, `tools`, `zotero`, `cli`.

## Deployment

Docker Compose (`compose.yaml`, values in `.env`; steps in `docs/deploy.md`). Containers: `db` (`pgvector/pgvector:0.8.7-pg17`), `cli` (the admin command, one-off: `docker compose run --rm cli <command>`), `server` (Task 9), `worker` and `grobid` (`grobid/grobid:0.9.1-crf`, Task 11), all but `db` and `grobid` from one image (`server/Dockerfile`). `server` and `worker` embed on the GPU when `compose.gpu.yaml` gives them one (opt-in through `COMPOSE_FILE` in `.env`), else on the CPU; a GPU lost while running (SAL's containers lose it nightly) moves the embedder to the CPU until a restart, which `scripts/gpu-check.sh` does from cron when no job runs. PyTorch on Linux is pinned to its CUDA 12.6 builds (drivers from 560). The idle worker embeds in portions (`IDLE_PORTION` texts), re-reading `embedding.when_idle` and `embedding.batch_size` between them. `worker` and `cli` reach GROBID at `http://grobid:8070` (`SCRIPTORIUM_GROBID_ADDRESS`).

| What | On the host | In the containers |
|---|---|---|
| Code, `compose.yaml`, `.env` (database password) | `/opt/scriptorium` | image |
| Database files (copy-on-write off) | `/srv/scriptorium/postgres` | `/var/lib/postgresql/data` |
| PDFs, holding area, parsed texts, run folders, backups, model | `/srv/scriptorium/data` | `/srv/scriptorium` |
| Settings | `/srv/scriptorium/settings/settings.toml` | `/etc/scriptorium/settings.toml` |
| Runs as | the deploying account's uid in the containers; no system account | |
| Web address | an entry in the server's Caddy to the `server` container on localhost; key only | |

The database address comes from `SCRIPTORIUM_DATABASE_ADDRESS` (set by Compose from `.env`). Development and tests use a local PostgreSQL, not the containers.

---

## Step 0: preparation

### Task 0: restructure the branch

- Merge `main` into `collaborative` (keeps this branch's README).
- Move into `server/src/scriptorium_server/`, as copies to develop freely: `tei.py`, `grobid.py`, `parsing.py` → `extraction.py` (`parse_pdf(item_key, pdf_path, content_hash, store, grobid)`), `apis.py` and `abstracts.py` → `sources/` (`apis.configure(contact_email, s2_api_key)` replaces the settings lookup), `versions.py` + `identifiers.py` + `names.py` → `identity.py`, `runs.py` → `jobs.py` (`new_run(runs_dir, kind, slug)`, `finish_run`), the embedder of `index.py` → `embedding.py` (`MODEL`, `DIM`), `citekeys.py`. Their tests move with them.
- Not moved: BibTeX. The personal version takes entries from Zotero's exporter; Task 9 writes the server's own.
- Delete everything else of the personal version from this branch: `app/`, `launchd/`, `skills/`, `.claude-plugin/`, `.mcp.json`, `scripts/` except `check_push.sh`, and the remaining modules and tests. They stay on `main`.
- Two `pyproject.toml` files. Server script: `scriptorium`. Client script: `scriptorium-client`.
- Done when: `uv run --directory server pytest` and `uv run --directory client pytest` both pass with the moved tests.

Development needs PostgreSQL 17 with pgvector on the development machine and a database `scriptorium_test`.

## Step 1: stores, settings, admin command, seed import

### Task 1: server settings

- `settings.py`: `load(path) -> Settings`, `show() -> list[(name, value, explanation)]`, `set_value(name, value)` with validation. TOML file holding only non-default values; path from `SCRIPTORIUM_SETTINGS`. Secret fields print as `set` / `not set`.
- Settings defined here: database address, data folder, surveillance day and hour, backup folder and days kept, per-request maximum, rate per member per minute, embedding batch size, GROBID address, outside-source keys, contact email for outside sources.
- Tests: `test_set_rejects_unknown_name`, `test_set_rejects_bad_value`, `test_show_masks_secrets`, `test_every_setting_has_an_explanation`.

### Task 2: database

- `migrations/0001_schema.sql` and `db.py`: `connect(address=None, schema=None)`, `migrate(conn)` (numbered files, applied once each). Tests take the `db` fixture: a migrated schema of their own in `scriptorium_test`.
- Tables: `items` (key, citation_key, type, title, title_norm, abstract, year, date, venue_id, publisher, category, doi, arxiv_id, other_ids, creators, data, provenance_kind, provenance_member, added_at, has_fulltext, embedding, tsv), `item_creators` (item, name_key, position), `passages` (item, idx, part, pages, text, artefact, embedding, tsv), `venues` (name, issns, adapter, source_id, publisher, category, subscribed, needs_filter, marker), `members` (name, key_hash, created_at, revoked_at), `files` (item, sha256, bytes, donated_by, donated_at), `jobs` (kind, payload, status, member, created_at, started_at, finished_at, error, run_dir), `usage_log` (at, member, request, inputs, reply, status, duration_ms, client_version, agent).
- Unique: `items.doi` and `items.arxiv_id` (lower-cased), `files.sha256`. Indexes: HNSW on both `embedding` columns, GIN on both `tsv` columns.
- Tests: `test_migrate_is_repeatable`, `test_vector_extension_present`, `test_doi_is_unique_ignoring_case`.

### Task 3: items and identity

- `identity.py`: the personal version's rules, unchanged in behaviour.
- `items.py`: `admit(conn, record, provenance_kind, member=None, *, relation=None, publisher=None, category=None) -> (key, created: bool)`; a record is a dict in Zotero's field names; also `holder(conn, identifiers)`, `get(conn, key)`, `to_record(row)`. Applies identity: an existing DOI or arXiv ID returns the existing item; a preprint of a held published item is recorded on it; a published version arriving after its preprint replaces it in place (same key, citation key and provenance; vector emptied) and keeps the preprint's identifier.
- Tests: the moved version tests, plus `test_admit_twice_gives_one_item`, `test_two_sessions_admitting_at_once_give_one_item` (review focus 1), `test_preprint_identifier_finds_published_item`, `test_provenance_kind_is_kept_from_first_admission`.

### Task 4: embedding

- `embedding.py`: `class Embedder` with `embed(texts)` and `embed_query(text, kind)`; `RealEmbedder` (model, GPU when present), `FakeEmbedder` (deterministic, word-sensitive, for tests). `embed_pending_items(conn, embedder, batch_size)`, `embed_pending_passages(...)` fill empty vectors in batches; `check_revision` refuses a model revision other than the one recorded in table `meta`. Passages keep `embed_text` (the text without citation markers) where it differs.
- Tests: `test_pending_items_get_vectors`, `test_artefact_passages_get_no_vector`, and one test marked `model` comparing the real embedder with the stored reference vectors.

### Task 5: jobs

- `jobs.py`: `enqueue(conn, kind, payload, member=None) -> id`, `claim(conn, runs_dir) -> Job | None` (one at a time, safe with several workers), `finish(conn, job, error=None, summary=None)`, `requeue_unfinished(conn)` at worker start, `run_worker(conn, runs_dir, handlers, poll_seconds, until_idle, stop)`; a handler is `(conn, job) -> summary` and must be safe to run twice; each job gets a run folder.
- Tests: `test_claim_gives_each_job_once`, `test_unfinished_job_runs_again_after_restart` (review focus 3), `test_failed_job_keeps_its_error_and_run_folder`.

### Task 6: seed import

The starting collection is the first member's existing library, taken in full from the personal version.

- Two inputs. The personal index (`index.sqlite`): items, folder placement, item vectors, passages and passage vectors. A records file: each item's full Zotero record (the index lacks volume, issue, pages, ISSN, exact date, structured creators), written on the member's machine by `scriptorium seed-export <file>` from Zotero's local API, read-only, without tags, collections or notes.
- `seed.py`, `scriptorium seed <index.sqlite> --member <name> [--records <file>]`: every item is created as it is (`items.insert`, no search for other versions) with provenance "donation"; category, publisher and venue come from its folder path; item vectors, passages (text, pages, part, artefact mark) and passage vectors are copied unchanged, since model and passage rules are the same. An item already present is skipped; one whose identifier another item holds is skipped and listed. An item missing from the records file is built from the index. Each extractions's PDF hash (MD5) goes to `reproduction_fingerprints`. Run folder with report.
- `scriptorium seed-files <folder>` moves to Task 11, where the file store and the stripping of annotations are built.
- Tests with a small fixture index: `test_seed_counts_match_source`, `test_seed_copies_vectors_unchanged`, `test_seed_twice_changes_nothing`, `test_seed_imports_no_tags_or_notes`, `test_export_writes_full_records_without_tags_collections_or_notes`.

### Task 7: admin command

- `admin.py` (Typer, script `scriptorium`): `members add|list|revoke`, `venues add|list|remove`, `jobs list|show`, `settings show|set`, `migrate`, `worker` (`serve` comes with Task 9). `members add` prints the key once and stores its hash. `members.py`: `add`, `authenticate(conn, key) -> member | None`, `revoke`, `listing`. Job handlers register in `admin.HANDLERS`.
- Tests: `test_member_key_is_shown_once_and_not_stored`, `test_revoked_key_is_refused`, `test_jobs_list_shows_failures`.

**Deploy 1:** the `db` container, the image, the schema. Load the seed.

## Step 2: authentication, API, retrieval, limits; client tools

### Task 8: authentication, usage log, limits

- `auth.py`: `handle(connect, request, name, inputs, run, per_minute)` wraps every request (key as `Authorization: Bearer`, client version and agent as `X-Scriptorium-Client` / `X-Scriptorium-Agent`; 426 for a client older than `MIN_CLIENT`). As planned: API key → member, else 401; rate per member, else 429 naming the limit; writes one `usage_log` row per request with inputs and the full reply. The client's version and agent name arrive as headers. No network address is stored.
- Tests: `test_unknown_key_is_refused`, `test_log_row_holds_inputs_and_full_reply`, `test_rate_limit_names_itself`, `test_log_holds_no_address`, `test_nothing_is_served_without_a_key` (the health check needs a key too).

### Task 9: retrieval and the API

- `retrieval.py`: `lookup`, `list_items`, `search_items`, `search_passages` (returns nothing until Step 3 fills passages), `item`, `facets`, `bibtex`. Filters: author, year, venue, publisher, category, type, has extractions, added since, provenance, item keys (a set sent back). The two searches also take an exact phrase. The caller states count, fields and order; the per-request maximum is the only cap.
- `lookup` of a DOI or arXiv ID not held: fetch from the registry, verify, `admit(..., "activity", member)`, return it. Registry unreachable or identifier unknown: say so, admit nothing.
- `api.py`: `create_app(connect, embedder, settings, registry)`; the routes of Table 1 plus `/v1/health`; find requests are POST with a JSON body, unknown inputs refused; a test writes `api/openapi.json` (with `SCRIPTORIUM_WRITE_OPENAPI=1`) and fails when it is out of date. `sources/crossref.py`: `fetch(kind, value)` asks Crossref for a DOI and DataCite for an arXiv ID. `scriptorium serve --host --port` (default 127.0.0.1:8765). Vector searches pass the query vector as a value and use pgvector's iterative scan; a search within `item_keys` is exact.
- Tests: `test_filters_combine_with_and`, `test_author_matches_any_name_form`, `test_search_within_item_keys_is_exact`, `test_lookup_of_unknown_doi_admits_it_once`, `test_lookup_with_registry_down_admits_nothing`, `test_reply_never_contains_a_member_name`, `test_request_over_maximum_names_the_limit`, `test_openapi_file_is_current`.

### Task 10: client core

- `settings.py`: file in the user's config folder, readable by that user only; `cli.py`: `scriptorium-client setup` (server address, API key), `scriptorium-client serve` (the MCP server).
- `http.py`: one function per server request; sends key, client version, agent name; turns "client too old", 401, 429 and unreachable into plain messages.
- `results.py`: `fit(reply, budget)` decides what enters the tool reply; a larger result is written whole to a file in the client's results folder, and the tool returns path, count and first page. Set tools: `set_read(path, page)`, `set_mark(path, keys, included)`, `set_export_bibtex(path)`.
- `tools.py`: class `Tools` (methods are the tools; `build_server()` registers them with FastMCP and reads the agent's name from the MCP session); find tools take `within_set` (a saved result's path, sent as the `item_keys` filter); the find and inspect tools of Table 1; `status` combines `/v1/health` with client version and whether Zotero and the plugin answer.
- Tests against a fake server: `test_each_tool_sends_the_request_in_the_contract`, `test_large_result_goes_to_a_file`, `test_set_file_round_trip`, `test_old_client_gets_one_clear_message` (review focus 4), `test_settings_file_is_private`, `test_status_reports_all_four_facts`.

**Deploy 2:** the API behind the server's front door, key only. First member keys. Check from a member's machine on each operating system: setup, status, a search.

## Step 3: files, extraction job, passage search

### Task 11: extraction job

- `scriptorium seed-files <folder>`: stores each PDF whose MD5 is in `reproduction_fingerprints`, stripped like a donation; other files are left alone. Test: `test_seed_files_stores_only_known_hashes`.
- `grobid.py` becomes a client of the GROBID address in the settings (no local install to start and stop).
- `extraction.py`: `process(donation)`: parse with GROBID; check the parsed title and authors against the item (or, for an identifier not held, admit it first); on mismatch fail with the reason and delete the held file; strip annotations and file author details; cut passages by the existing rules; store text, then embed; move the PDF to the file store by content hash; set `has_extractions`.
- Tests with stored TEI: the moved passage tests, `test_wrong_document_fails_and_is_not_kept` (review focus 2), `test_annotations_are_stripped`, `test_same_file_twice_is_stored_once`, `test_donation_outside_collection_creates_item`.
- As built (2026-11-12):
  - Migration `0002`: `files` and `reproduction_fingerprints` keyed per file AND item (one PDF can serve two items; the seed lost two awaited rows to this); `files.source_md5` = MD5 of the file as it arrived (the stored file is stripped, so its bytes differ; TEI and awaited rows know a PDF by the original). Running `seed` again restores awaited rows for items present without a stored PDF.
  - `reproduction_store.py` (pikepdf, MPL-2.0, with Pillow and lxml): strip = annotations except links, form, document information, XMP metadata, embedded files; same input gives the same bytes; stored by SHA-256 under `pdfs/`. Text printed on pages stays.
  - `grobid.py`: HTTP client of `grobid.address` (waits for GROBID to answer, retries "busy"); `SCRIPTORIUM_GROBID_ADDRESS` overrides the setting.
  - Download stamps: `stamps.py` removes "Downloaded from/on … by/at <who> … <date>" stamps, their terms-of-use tails and split-off access lines from passages; `tei.passages` applies it (PARSER_VERSION 4); `scriptorium passages clean-stamps [--apply]` cleans the seeded passages (measured on the seed's source index: 2,428 passages in 1,503 items changed, 532 deleted; of the changed, 1,902 footnotes, 496 body, 30 appendix; about 30 stamp fragments split by GROBID remain), every change recorded in its run folder. Tests: `test_stamps.py`, `test_cleanup.py`.
  - `fulltext.accepted_by` / `mismatch`: accepted when the PDF's first-page DOI is the item's, the title GROBID read is the same (similarity ≥ 0.85, or one begins the other), or the item's title of five words or more is on the front of the paper (header + first 300 body words; no footnotes or references, so a paper that cites the item is refused). Shared authors are not enough. Measured on the seed's parsed PDFs: own item 237 of 14,838 rejected (1.60%: news pieces whose printed headline differs, pages holding several pieces, some PDFs attached to the wrong item); against 72,277 likely wrong items (title cited in the PDF, shared author) 24 accepted (0.03%), 21 of them the same paper recorded twice. Rules dropped after measuring: near title + shared author, shared author + title words (together 690 wrong accepts against 75 right).
  - `fulltext.process` (job kind `fulltext`; payload `file` + `item` or `identifier`, else the first-page DOI): an unknown identifier is fetched and admitted (provenance donation, kept even when the PDF is rejected); an item with a stored PDF keeps it; the seed's awaited PDF is stored without parsing; a rejected PDF (`Rejected`: not the publication, unreadable, unknown identifier) is deleted with its reason as the job's error; when GROBID or the registry cannot be reached the file stays and `scriptorium jobs retry <id>` runs the job again. The TEI is stored only for a kept PDF.
  - `scriptorium seed-files <folder>`: stores awaited PDFs by MD5, committed per file; unreadable ones listed and still awaited.
  - `jobs.fresh_run` gives runs started in the same second folders of their own.
  - The worker, when its queue is empty, embeds every item and passage still without a vector (`embedding.embed_pending`): items admitted by a lookup or a donation had none until now. `jobs retry` refuses a donation rejected for good (its file is gone).
  - `grobid` container: `init`, no core dumps, `GROBID_MEMORY` (6g), per GROBID's documentation. Stripping has not yet met a real PDF: the first real test is a small batch at Deploy 3.

### Task 12: files on both sides

- Server `reproductions.py`: `POST /v1/files` (PDF and identifier → holding area and a job; replies at once), `GET /v1/files/{key}`, `GET /v1/files/held` (identifiers with extractions), `GET /v1/donations` (the member's own: waiting, done, failed with reason).
- Client tools: download PDF (to the client's PDF folder), donate PDF (one file or a folder; skips what `/held` lists), donation progress.
- Tests: `test_upload_replies_before_processing`, `test_progress_shows_only_own_donations`, `test_donate_folder_skips_held`, `test_download_saves_the_same_bytes`, `test_passage_search_finds_donated_text`.
- As built:
  - Routes: `POST /v1/files?identifier=|item=` (the PDF as the request body, `application/pdf`; at most `limits.upload_megabytes`, default 100); `GET /v1/files/held` (key, DOI, arXiv ID and the MD5 of each held PDF as donated); `GET /v1/files/{key}` (item or citation key; 404 says when the extractions is held but not the PDF); `GET /v1/donations?count=&offset=`. "Held" = a stored PDF (`files`), not `has_extractions`.
  - The usage log never holds a PDF: uploads are logged by identifier, size and SHA-256, downloads by key, SHA-256 and size, the held list by its count.
  - Holding files are named by the server (`holding/<uuid>.pdf`), never from the client's file name.
  - Migration `0003`: `jobs.summary`. Donation states: waiting, processing, stored, already held, rejected (with the reason), failed (an administrator can run it again); the job payload records the item the PDF went to (`resolved`).
  - Client tools `download_pdf` (into `pdf_dir`, checked against the server's SHA-256), `donate_pdf` (one PDF with its DOI or arXiv ID, or a folder and its subfolders; skips PDFs the server holds by MD5 or identifier and PDFs this machine sent before, recorded in `donations.jsonl` beside the results folder; at most 20 per call, stops at the rate limit; call again to continue), `donation_progress`. No new packages.
  - Upload guard: nothing is read before the key is known and the declared size is within the limit; a body without a declared size is read only up to the limit.
  - With no identifier, the PDF's first-page DOI or arXiv ID names the publication, else its title when exactly one item has it (title of five words or more). Measured on the seed's parsed PDFs: 11,722 by DOI, 2,706 by title, 408 by neither (2.7%).
  - A failed (not rejected) donation shows the member a fixed sentence; the error stays in the job for the administrator.
  - `donate_pdf`: a file the server refuses (400, 413) is reported and recorded, and the batch goes on; an unreachable server stops the batch with nothing recorded; MD5s are cached in `hashes.json` by path, size and modification time. Client version 0.2.0.
  - Notice: `client/notice.py`; `build_server` asks once per agent session, before any request reaches the server, through the agent app's dialog: on a 2026-07-28 connection by returning an "input required" result (the app asks, then calls again), on an older one by `ctx.elicit`. Only "yes" is agreement; anything else refuses and the next request asks again. `scriptorium-client notice` prints the text. Tests: `test_each_session_asks_the_member_once_before_any_request`, `test_an_agent_app_that_cannot_ask_gets_no_results`; `test_calls_at_once_ask_once`, `test_an_older_connection_asks_the_member_directly` (the test client's `mode="legacy"`). Calls arriving while the question is open wait for its answer (up to 10 minutes). Client requires FastMCP >=4.1.8,<5.

**Deploy 3:** the `worker` and `grobid` containers; donate a handful of PDFs end to end.

## Step 4: Zotero exchange

**Naming (2026-11-18):** in the code a member's PDF handed to the server is a PDF upload, and a PDF handed to a member a PDF download; "donation" is a word for members only (tool descriptions, the notice, progress messages, the docs). Renamed from the names used above: tools `pdf_download`, `pdf_upload`, `pdf_upload_progress`; `GET /v1/pdf_uploads` with reply fields `upload` and `uploads`; columns `files.uploaded_by` and `uploaded_at`; provenance value `pdf_upload` (migration 0005); the client's ledger `pdf_uploads.jsonl`. Client 0.3.0; the server serves no older client.

### Task 13: plugin read functions

- `zotero-bridge` 0.1.9: `items/identifiers` (DOIs and arXiv IDs of the member's items, nothing else), `attachments/pdfs` (for chosen collections or the whole library: item identifier and file path of each PDF).
- Checked by hand in Zotero on one machine per operating system; recorded in the task's commit message.

### Task 14: client Zotero tools

- `zotero.py`: `add_items(keys)`: fetch each item and its PDF where held, skip identifiers already in Zotero, create through the plugin, attach the PDF by the member's Zotero file settings. `donate_pdfs(scope)`: list PDFs through the plugin, compare with `/held` locally, show the count, upload on confirmation.
- Tests against a fake plugin: `test_add_skips_items_already_present`, `test_add_never_updates_or_deletes`, `test_donate_sends_only_pdf_and_identifier`, `test_donate_compares_locally`, `test_zotero_closed_says_so_and_writes_nothing` (review focus 5).

**As built (2026-11-18):** the plugin is `scriptorium-bridge` 0.2.0 (folder renamed from `zotero-bridge`), cut down to five functions: `ping`, `items/identifiers`, `items/create` (into a top-level collection "Scriptorium", made when missing), `attachments/import` (a stored file), `attachments/pdfs` (by collection names, with subcollections). The editing and deleting functions of the personal version are gone. Client: `zotero.py` (`Bridge`, `identifiers_of`, `zotero_item`) and the tools `zotero_add_items(keys, from_set, pdfs)` (25 per call; a ledger `zotero_added.jsonl` for items without an identifier) and `zotero_pdf_upload(collections, confirm)` (nothing sent without `confirm`; shares the upload loop and ledger with `pdf_upload`). Both tools are always registered and say so plainly when Zotero or the plugin does not answer. Server settings `reproductions.download` and `reproductions.upload` switch the two directions of PDF transfer. Tests: `client/tests/test_zotero.py`.

**Deploy 4:** the plugin as a release file; one member per operating system adds items and donates.

## Step 5: backup

### Task 15: backup and restore

- `backup.py`, `scriptorium backup` and a nightly timer: database dump and PDFs added since the last run, to the backup folder, older runs removed after the days kept.
- `scriptorium restore <run>` into an empty database and file store.
- Tests: `test_backup_then_restore_gives_the_same_counts`, `test_old_backups_are_removed`. On the server: one real restore into a scratch database before members rely on it.
- As built (2026-11-13):
  - `backup.py`: each table written with `COPY` inside one repeatable-read transaction (the database as it was at one moment; the server keeps running) to `runs/<YYYY-MM-DD-HHMMSS>/tables/<table>.copy.gz`; `manifest.json` written last (migrations, columns and row counts per table, file counts); a run folder without it is unfinished. No `pg_dump`: the server image holds no PostgreSQL programs, and the tests restore into a second schema.
  - Files: `files/pdfs/` and `files/tei/` in the backup folder are one copy each of the held PDFs and the parsed extractions (added to the plan: passages can only be cut again from the parsed texts), added to by each backup; never removed from (a PDF taken out of the collection is removed there by hand). Not backed up: the holding area (unstripped donations), run folders, the model, the settings file.
  - `prune`: run folders older than `backup.days_kept`, and unfinished ones older than a day, are removed; the newest finished backup always stays.
  - `scriptorium restore <run|latest> [--database-name] [--data-folder]`: refuses a database with tables or a data folder with PDFs or parsed texts; builds the schema with the backup's migrations (`db.migrate(only=)`), loads the tables in the order their references need, checks every row count against the manifest, continues the numbering, applies later migrations, copies back the PDFs the database refers to and the parsed texts. A backup made with migrations this server lacks is refused.
  - Further tests: `test_second_backup_copies_only_new_files`, `test_restore_refuses_a_target_that_is_not_empty`, `test_restore_refuses_a_backup_it_cannot_read`, `test_backup_and_restore_commands`.
  - The nightly run is a line in the administrator's crontab (docs/deploy.md), not a timer in the containers.

## Step 6: intake job

### Task 16: sources and the intake job

- `sources/`: `class Source` with `surveillance(venue, since) -> iterator of records` in one common item form; `Crossref`, `OpenAlex`; `abstracts.fill(record)` trying Crossref, OpenAlex, Semantic Scholar, Scopus, Springer in order; an empty abstract counts as missing.
- `intake.py`: `run_intake(venue_ids=None, since=None)`: for each subscribed venue not marked `needs_filter`, surveillance by index date from the venue's marker, admit, fill abstracts, embed, advance the marker. Venues marked `needs_filter` are skipped until the filter exists.
- Tests with recorded replies: `test_surveillance_pages_until_exhausted`, `test_marker_advances_only_after_success`, `test_rerun_admits_nothing_new`, `test_needs_filter_venue_is_skipped`, `test_abstract_chain_stops_at_first_hit`.
- The outside sources' current access terms are checked before this task starts.
- Admin command gains `backfill [--venue] [--from]`; `venues add` enqueues that venue's backfill. Test: `test_venues_add_enqueues_backfill`.

**As built (2026-11-16, first part):** the backfill source is OpenAlex, not Crossref (decided 2026-11-16: OpenAlex records carry each paper's type, language and retraction flag, which the surveillance rules need; Crossref labels nearly everything "journal-article"). `sources/openalex.py`: `works()` (cursor paging by primary-location source ID and publication date), `to_record()` (as-printed author names first), `rule()` (types article, review, conference-paper and software-paper, the last two added 2026-11-16 after the count comparison; not retracted; English). `intake.py`: `backfill()` admits each kept work under the venue's own name and records its `openalex_id` (migration 0004), so a re-run adds only what is new, DOI or not; counts to the run folder. Admin: `venues import <csv>` (the journal list; MIXED marked needs_filter; a duplicate name gets its publisher added), `backfill --all | --source-id`, a job kind `backfill`; setting `sources.openalex_api_key`. Not built yet: the abstract fill for surveilled items (not now, decided 2026-11-16), weekly surveillance (OpenAlex's "changed since" filter needs a paid plan; Crossref's index-date filter is free), the MIXED paper filter. Pilot (15 journal records, 13,644 papers): $0.014 and about 2 minutes. `fetch <list.csv> --out <folder>` saves each journal's works to `<source_id>.jsonl.gz` with a checklist, without the database. `load.py`: `Loader` reads the collection's identifiers, titles and keys into memory once and decides each work there; plainly new works are written by COPY, 5,000 at a time (`BATCH`), a work whose DOI or title the collection may hold goes through `intake.admit_record` (the one-by-one path), and a batch that cannot be written falls back to it; `read_abstracts()` fills abstracts from `{doi, abstract}` files. Admin: `load <folder> --all | --source-id [--abstracts <file>]`, counts in `runs/load/`.

**As built (2026-11-18, multidisciplinary journals):** a venue marked `needs_filter` is no longer skipped: only its works whose primary topic OpenAlex places in the Social Sciences domain are admitted (`openalex.rule(work, social_only)`, drops counted as `domain: <name>`). The fetch stores `primary_topic`; `load --labels <file>` supplies the domain of works fetched without it.

**As built (2026-11-23, weekly surveillance):** `surveillance.py`: `surveil()` asks OpenAlex for the subscribed venues' works of the last 90 days by publication date (setting `surveillance.window_days`; the "created since" filter needs a paid plan, checked 2026-11-23), 50 venues to a request (`openalex.pages()`, at most 100 sources and 200 works per request), 8 requests at a time. Each reply is settled as it arrives: one query finds the works held by their OpenAlex ID; the rest go through `openalex.rule()` and `intake.admit_record()`. A held item without an abstract takes the one OpenAlex has since; items still without one are looked up at Scopus and Springer (`fill_abstracts(sources=...)`), and an item given an abstract loses its vector so the worker embeds it again. Admin: `surveil [--days] [--dry-run] [--parallel] [--max-cost]`, run from the crontab; counts in `runs/surveillance/`. No venue marker is used: the overlapping window and the OpenAlex ID make a run repeatable.

**As built (2026-11-23, admin menu and schedule):** six admin requests under `/v1/admin/` (`adminmenu.py`: overview, settings, members, venues, runs, jobs), one client tool each, refused with 403 to members without the admin mark (`members.admin`, migration 0006; set only by `scriptorium members admin <name> [--remove]`). A request that changes something returns a preview and changes nothing until sent with `confirm`; each change is a row in `admin_log` (member, action, target, before, after); a new member's key is in the reply once and in no log. Through the menu: every setting except secrets and the host settings (`database.address`, `data.folder`, `backup.folder`, `grobid.address`); `settings.describe()` gives value, default, accepted values and when a change takes effect. The limits are now read at each request, so they take effect at once. New settings `surveillance.max_cost` and `surveillance.parallel`; `surveillance.day` defaults to monday and takes `off`. The schedule moved from the crontab into the worker (`schedule.py`): before each look at the queue, at most once a minute, it queues a `surveillance` job and a `backup` job for the moment `surveillance.day` and `surveillance.hour` name, once per moment (the jobs carry it in their payload), up to twelve hours late. Both kinds are worker jobs (`admin.job_handlers`), also queued by `admin_runs start`; the commands `surveil` and `backup` remain for the host. `venues.py` holds subscribe, unsubscribe and the listing for both the command and the menu. Client 0.4.0: the admin tools are registered when the client's own note (`admin.json` beside its ledger, written after the first request of a session) or the setting `admin` says the member is an admin; nothing is asked of the server before the notice is accepted; a new admin's tools are added during the session. Tests: `test_adminmenu.py` (9), `test_schedule.py` (7), and in `test_admin.py`, `test_client.py`.

**As built (2026-11-24, collections and the search record):** `collections.py` and migration 0007: tables `collections` (member, kind history or active, name, workflow, request, created and updated) and `collection_items` (collection, item, rank, added; primary key the pair; indexed by item), with an index by member, kind and date and a unique name per member among active collections. Six requests under `/v1/collections/` (list, show, add, record, remove, edit), one client tool each (`collections`, `collection`, `collection_add`, `history_record`, `collection_remove`, `collection_edit`); every request looks only at the calling member's collections and answers 404 for another's. A collection is named by its number or, when active, by its name; adding to an unknown name makes the collection. `record` stores a workflow run as a history (ranks follow the order sent; a long run continues with the number the first call returned); `edit` renames, keeps a history as active, or deletes. The find requests take the filter `collections`, resolved to item keys for the member; `/v1/items/{key}` also returns the member's collections that hold the item, with names, what was asked and rank. Usage log: a search's or list's entry holds `ranking` (key, rank, score of each returned item) beside the reply, and every entry the server's commit (`usage_log.server_commit`). Client 0.5.0 sends a saved result to a collection in portions of 500 keys. Tests: `test_collections.py` (12), three in `test_client.py`. Not built: the workflows that call `history_record`; anything shown to other members.

**Deploy 6:** the weekly surveillance timer. Subscribe the first venues and run their backfill. Data now accumulates for the intake-filter question.

---

After the hub: workflows, then collaborative features, then the rest, each with its own plan.
