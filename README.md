<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/banner-dark.svg">
  <img src="docs/assets/banner-light.svg" alt="scriptorium" width="100%">
</picture>

# Scriptorium collaborative: design spec

## 1. Purpose

Software for a shared literature collection that an institution runs on its own server and its members use through AI agents. This repository provides the software; the institution provides the content and decides who may log in. The server maintains a large collection, embeds and indexes it, and serves it to agents as MCP tools. Members connect their own agent app to the server's address and log in with their institutional account. Nothing is installed on a member's machine. Design is subject to change during development and testing.

Connecting an agent: `docs/connect.md`. Installing a server: `docs/deploy.md`.

## 2. Architecture

```
 MEMBER                                  SERVER (the institution's Linux server)

┌──────────────────────────┐             ┌──────────────────────────────────────────────────┐
│ AGENT APP                │    HTTPS    │ FRONT DOOR  HTTPS reverse proxy                  │
│ any app that supports    ├────────────►└───────────────────────┬──────────────────────────┘
│ remote MCP servers with  │ MCP + login ┌───────────────────────┴──────────────────────────┐
│ a login (OAuth)          │    token    │ SCRIPTORIUM SERVER  (Python process, FastAPI)    │
└────────────┬─────────────┘             │ ┌──────────────────────────────────────────────┐ │
             │ member logs in            │ │ MCP ENDPOINT /mcp  agent-facing tools        │ │
             │ in the browser            │ │ (Table 1); one tool = one API request        │ │
┌────────────┴─────────────┐             │ └──────────────────────┬───────────────────────┘ │
│ LOGIN PROVIDER           │   public    │ ┌──────────────────────┴───────────────────────┐ │
│ OpenID Connect, run by   │◄────────────┤ │ AUTHENTICATION  login token → member ·       │ │
│ the institution          │    keys     │ │ notice accepted · rate limit · usage log     │ │
│ (e.g. Keycloak)          │             │ └──────────────────────┬───────────────────────┘ │
└──────────────────────────┘             │ ┌──────────────────────┴───────────────────────┐ │
                                         │ │ API /v1                                      │ │
                                         │ └────┬────────────┬─────────────┬──────────┬───┘ │
                                         │ ┌────┴─────┐ ┌────┴─────┐ ┌─────┴─────┐ ┌──┴───┐ │
                                         │ │RETRIEVAL │ │FILES     │ │COLLECTIONS│ │ADMIN │ │
                                         │ │lookup    │ │PDF upload│ │a member's │ │MENU  │ │
                                         │ │filter    │ │→ job     │ │own lists  │ │      │ │
                                         │ │semantic  │ │queue     │ │.bib in    │ │      │ │
                                         │ │keyword   │ │          │ │and out    │ │      │ │
                                         │ └────┬─────┘ └────┬─────┘ └─────┬─────┘ └──┬───┘ │
                                         └──────┼────────────┼─────────────┼──────────┼─────┘
                                         ┌──────┴────────────┴─────────────┴──────────┴─────┐
                                         │ STORES                                           │
                                         │ DATABASE  PostgreSQL + pgvector: items with      │
                                         │ abstracts, passages, vectors, keyword index,     │
                                         │ members, collections, usage log, job queue       │
                                         │ FILE STORE  disk: PDFs by content hash, parsed   │
                                         │ extractions                                       │
                                         └────────────────────────▲─────────────────────────┘
                                                                  │ takes jobs, writes results
                                         ┌────────────────────────┴─────────────────────────┐
                                         │ JOBS  (one worker process, one queue, a run      │
                                         │ folder per job)                                  │
                                         │ · surveillance: outside sources → items → embed       │
                                         │   title + abstract                               │
                                         │ · extractions: PDF → check against item → GROBID   │
                                         │   → passages → embed                             │
                                         │ · backup                                         │
                                         │ Embedding: Qwen3-Embedding-0.6B (GPU or CPU)     │
                                         └────────────────────────┬─────────────────────────┘
                                                                  │ HTTPS
                                         ┌────────────────────────┴─────────────────────────┐
                                         │ OUTSIDE SOURCES  OpenAlex (surveillance) · Crossref,  │
                                         │ DataCite (lookup) · Scopus, ScienceDirect,       │
                                         │ Springer Nature (abstracts)                      │
                                         └──────────────────────────────────────────────────┘
                                         ┌──────────────────────────────────────────────────┐
                                         │ ADMIN COMMAND (on the host)  install and repair, │
                                         │ login settings, source keys, the admin mark      │
                                         └──────────────────────────────────────────────────┘
```

**Table 1. Agent-facing tools and corresponding server requests**

| Group | Tool | Server request | Acts on |
|---|---|---|---|
| find | `lookup` | `/v1/lookup` | Identifiers (DOI, arXiv ID), exact titles. An identifier not held is fetched, verified and added |
| find | `list_items` | `/v1/items` | Items by filters only; counts |
| find | `search_items` | `/v1/search/items` | Title + abstract vectors, within filters |
| find | `search_passages` | `/v1/search/passages` | Paragraph vectors of the extractions the member may read, within filters |
| inspect | `item` | `/v1/items/{key}` | One item in full |
| inspect | `facets` | `/v1/facets` | Values a filter can take, with counts |
| inspect | `bibtex` | `/v1/bibtex` | Chosen items, formatted |
| inspect | `status` | `/v1/health` | Server reachable, collection size, what the server accepts, whether the member is an admin |
| collections | `collections` | `/v1/collections/list` | The member's collections, with item counts |
| collections | `collection` | `/v1/collections/show` | One collection with its items, in its own order |
| collections | `collection_add` | `/v1/collections/add` | Items into an active collection; a new name makes one |
| collections | `collection_remove` | `/v1/collections/remove` | Items out of a collection |
| collections | `collection_edit` | `/v1/collections/edit` | Rename; keep a history as active; delete |
| collections | `history_record` | `/v1/collections/record` | A workflow run: what was asked, the items found, ranked |
| exchange | `bibtex_import` | `/v1/bibtex/import` | The text of a member's .bib file: entries with a DOI or arXiv ID are looked up and added; the rest are reported |
| exchange | `export` | `/v1/export/link` | A link to a collection as a .bib file or a table with ranks |
| exchange | `pdf_upload` | `/v1/upload/link` | An address that accepts a set number of the member's PDFs for a short time |
| exchange | `pdf_upload_progress` | `/v1/pdf_uploads` | The member's uploads: waiting, done, failed |
| admin | `admin_overview` | `/v1/admin/overview` | Admins only. Collection, uploads, schedule and last runs, members, requests, disk, changed settings |
| admin | `admin_settings` | `/v1/admin/settings` | Admins only. Every setting; change one (not secrets, not host-only settings) |
| admin | `admin_members` | `/v1/admin/members` | Admins only. Members with activity; revoke |
| admin | `admin_venues` | `/v1/admin/venues` | Admins only. Subscribed venues with item counts; subscribe, unsubscribe |
| admin | `admin_runs` | `/v1/admin/runs` | Admins only. Surveillance runs and backups; start one |
| admin | `admin_jobs` | `/v1/admin/jobs` | Admins only. Jobs and failures; retry |

Filters (find tools): author, year, venue, publisher, category, type, has extractions, added since, provenance, the member's collections, keyword text (whole words, "phrases", `or`, -word; in all fields, the title, the abstract, the authors or the venue). The two search tools also take an exact phrase (keyword index).

## 3. Server

- **Collection.** One item per publication, with abstract; extractions for the items whose PDF is held. Read-only for members.
  - Sources: subscribed venues (journals so far; 2020 onwards); members' PDF uploads and .bib imports from any venue; any publication a member's lookup leads to, admitted once its identifier is verified at the registry.
  - Provenance: every item is `surveillance` (taken from a subscribed venue, at its first run or a weekly one) or `user_activity` (brought in by a member's lookup, import or upload, with that member); no other value.
  - Kinds: the setting `collection.admitted_types` names the Crossref types members may bring in by a lookup, an import or an upload (default: journal-article, proceedings-article, posted-content, report, report-component, dissertation, peer-review, standard; books and chapters may be named; containers and non-documents may not). A publication of any other type is never added; the reply says so. No type is relabelled: the source's own type name is kept with the item (`sourceType`).
  - Licence: every item's licence is read from OpenAlex, at surveillance or by the worker within minutes of entry; no reading, or none found, counts as closed.
  - Provenance per item, usable as a filter. Members see its kind only (subscribed venue, upload, member activity).
  - Identity: one item per publication, matched by DOI or arXiv ID, else title and authors. Published version only; a preprint's identifier is recorded on the published item and finds it.
- **Web service.** FastAPI under Uvicorn, behind the server's HTTPS front door.
  - MCP endpoint at `/mcp` (streamable HTTP), the one door for agents. A request without a login is answered 401 with a pointer to the document that names the login provider (`/.well-known/oauth-protected-resource`). Each tool makes one `/v1` request inside the server with the member's own token, so authentication, limits and logging happen in one place. Admin tools are listed for admins only, and refused to everyone else by the API. A long reply is cut to its first rows and says so.
  - API under `/v1`: one request per tool (Table 1); described in `api/openapi.json`.
  - Web page at `/`: what Scriptorium is, open to all; the collection's contents and a keyword search, for members. Its sign-in is being reworked.
  - The server keeps no per-member results; a member's collections are the lists they chose to keep.
- **Login.** Members log in at the institution's OpenID Connect provider, in the browser, started by their agent app (authorization code with PKCE; one public client for agent apps, no secret). The server holds no secret and no password: it checks each token's signature, issuer, expiry, audience and client. There are no API keys.
  - A member is the provider's address plus its identifier for the person, made at the first login. No name or email address is read or stored.
  - Everyone the provider lets in is a member. A member can be revoked.
- **Notice.** Before a member's first request is served, they accept a notice saying what Scriptorium receives and records. The agent app shows the question itself (MCP elicitation); an app that cannot gets a personal link to a page. The server records the acceptance per member and notice text, and asks again when the text changes.
- **Collections.** A member's own lists of items, private to them. History = recorded by a workflow run (what was asked, the items found with their rank). Active = named by the member; filing an item under a name is how it is labelled. A history can be kept as an active collection; either kind can be deleted by its member. A collection is also a filter of the find requests.
- **Exchange with a member's own tools.** By file, with any reference manager: .bib in (`bibtex_import`), .bib or a table out (`bibtex`, `export`). PDFs in by upload. Whether the server accepts PDFs and whether it hands them out are two settings; no tool hands out PDFs at present.
- **Links.** Upload addresses, export links and notice pages are personal links: one purpose, short-lived, a set number of uses, stored as hashes, never written to the usage log.
- **Limits.** A maximum per request, a rate per member, and a number of uploads per member per day. A refused request says which limit it hit.
- **Database.** PostgreSQL with pgvector, run as a server: tables, keyword search and vector search in one place.
- **Jobs.** The background layer that fills the stores. One worker process takes entries from the job queue and writes results back; a run folder per job.
  - Surveillance: subscribed venues through OpenAlex, by index date with a marker per venue; research papers in English that are not retracted. Abstracts that are missing are looked up at Scopus, ScienceDirect and Springer Nature where their keys are set. Backfill once, at setup; weekly surveillance after.
  - Acquisition, after each surveillance: for every item without extractions, the text is looked for at sources that publish it in machine-readable form: PubMed Central's open-data bucket (publisher JATS XML, matched by DOI through PMC's identifier table) and Semantic Scholar's full-text dataset (its weekly diffs, matched by DOI or arXiv ID; one keyed request a week). No PDF is fetched and no publisher website is asked. Each extraction records its source, the source's identifier, and the version of the work in OpenAlex's terms (submittedVersion, acceptedVersion, publishedVersion); a later version replaces an earlier one, and extractions made from a member's upload are never replaced. Items are looked for whatever their licence; who may read the extractions is decided per request by the layer policy.
  - Passages: one cutter for every format (`passages.py`); a reader per format (`tei.py` for GROBID's output, `readers/jats.py`, `readers/s2orc.py`) hands it paragraphs with their section headings.
  - Outside hosts: every request is paced per host, a wait the host asks for is obeyed, a host that keeps refusing is left alone for a time that outlasts the job, and requests per host and day are counted (`sources/hosts.py`).
  - Extraction job: parse (GROBID), check the PDF against its item (DOI on the first page, or title), strip annotations and file metadata, cut into paragraph passages (references, captions and tables excluded; publishers' download stamps removed), store, embed. A PDF outside the collection creates a verified item. A rejected PDF is deleted, with the reason in the member's upload progress.
- **Schedule.** The worker starts the weekly surveillance and, after it, the acquisition and the backup, at the day and hour in the settings.
- **Backup.** Weekly and on request, Scriptorium data only: every table of the database and new PDFs, parsed texts and source texts, kept for a set number of days, to a folder on the server. Restore is a host command.
- **Admin menu.** For a running server, from an admin's own agent (the admin tools of Table 1). Every change is previewed first, made on confirmation, and logged with before and after.
- **Admin command.** On the host. Install and repair; the login settings; keys for outside sources; the places of the server's parts; how long backups are kept; the admin mark. A login in the wrong hands can therefore not make more admins, point the server at another login provider, or shorten the backups.
- **Settings.** One readable file, each setting with a one-line explanation. Keys for outside sources are shown as set or not set. Venues and members are data, not settings.
- **Deployment.** Docker Compose: `db` (PostgreSQL with pgvector), `server` and `worker` (one Scriptorium image), `grobid` (GROBID's image). All data in one folder on the host, mounted into the containers; the admin command runs in a container.

## 4. Members' side

- **Agent app.** Any app that supports remote MCP servers with an OAuth login. It needs the server's address and the client ID the login provider knows agent apps by. Nothing else is assumed about it.
- **Where the login is kept.** By the agent app. An app that runs on the member's machine keeps it there; a provider's chat app keeps it on the provider's servers and reaches Scriptorium from there.
- **Files.** An agent that can read the member's files sends PDFs and .bib files itself. An agent that cannot says so; the member then uses an app that can.
- **Web page** (`web.py`, `web/index.html`, at `/`). For a member in a browser, signed in through the same login: search by meaning or by words with filters (types, venues, collections, authors with suggested names, years, full text); results chosen together go into a collection or out as BibTeX; the member's collections (find, show, export .bib or .csv, import a .bib file, upload PDFs with progress, rename, delete); the member's history. It calls the same `/v1` requests as the agent tools, plus `/v1/authors` (name suggestions), `/v1/history` and `/v1/history/show`. `scripts/preview_page.py` serves the page with sample contents for work on its design.
- **History** (`history.py`). A member's own searches and lookups, read from the usage log: nothing more is stored. A member can clear it on the web page (`/v1/history/clear`, refused to an agent's login): the log rows of their searches, listings and lookups are deleted for good. Listing a collection, counting, and later pages of a listing are not entries.
- **Results.** A reply holds a limited amount of text. The full, ranked result of a search is kept by recording a history and fetched whole through an export link.

## 5. Users and data

- Policy per layer: `metadata.access`, `extractions.access`, `reproductions.access`, each `open` (every member) or `closed` (every member when the publication's licence is open by `licences.open`, otherwise only a member who demonstrated possession). Defaults: open, closed, closed. Under closed metadata only the abstract is withheld; title, authors, venue, year and identifiers go to every member. Search uses title and abstract of every item in all cases.
- Demonstration of possession: a member uploaded a reproduction of the publication that passed the publication check. One record per member and item (table `possession`), read by all three layers. Nothing else demonstrates it.

- An item has three layers, each under its own rule and its own settings. METADATA: title, authors, venue, abstract, licence, the source's type; every member reads it. EXTRACTIONS: what is extracted from the publication's text (passages and their vectors; later tables or figures); open or closed by the licence (`licences.open`). REPRODUCTIONS: copies of the publication itself (the PDF); kept and handed out only as `reproductions.storage` and `reproductions.download` say.

- An upload sends the PDF only. The uploader is noted per file. The extractions of a publication with an open licence (Creative Commons or public domain, as OpenAlex records it for the primary location) is searchable for all members; any other extractions only for members who uploaded a PDF of that publication.
- `reproductions.storage` (all, open, off) decides which PDFs are kept once their extractions are made. A PDF that is not kept is deleted when its passages are stored; its MD5 is remembered, so the same file is recognised later. `scriptorium reproductions discard` deletes held PDFs the setting does not keep.
- A member is named by the login provider's identifier. No tool reply to another member names a member; admins see members by identifier.
- Usage log: maximal. One entry per request of a member: time, duration, member, the request with all inputs (query text and filters included), the full reply or the error, the route, the agent app's name, the server's code version. A search's entry also holds each returned item's key, rank and score. A request without a valid login leaves no entry. Network addresses are not logged. Conversations between a member and their agent are not sent to the server.

## 6. Status

Built: the collection with surveillance (the first run per venue and the weekly run), retrieval, extractions from uploaded PDFs and from PubMed Central and Semantic Scholar (acquisition), collections, exchange by file, login, notice, the MCP endpoint, the admin menu, backup.

Not built yet: workflows (search, discovery, interrogation) as instructions the server hands to the agent; surveillance of proceedings and preprint servers; features for members working together; acquisition from the Elsevier and Springer Nature APIs.

Wish list: cross-encoder reranking of the top retrieval results (Qwen3-Reranker-0.6B), switched by a setting, adopted only if a test shows it helps.

## 7. Open questions

- Who may become a member where the login provider covers more people than the institution wants to admit (a required role or group).
- Whether members may read extractions without an open licence that other members uploaded; closed until the institution's licences are clear.
- Agent apps that can only register themselves with a login provider automatically.
- Workflows: redesigned for agents that connect directly; includes screening at scale and personal alerts.
