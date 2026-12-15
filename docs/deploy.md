# Deploying the Scriptorium server

The server runs as a set of Docker containers described in `compose.yaml`: PostgreSQL with pgvector (`db`), the web service (`server`), the job worker (`worker`), GROBID (`grobid`, which parses PDFs) and the admin command (`cli`). `server`, `worker` and `cli` run one Scriptorium image; `db` and `grobid` run their projects' own images. Everything that must outlive a container is kept in one folder on the host, so containers can be rebuilt or replaced without loss.

## Requirements

- Linux with Docker and Docker Compose.
- A folder for the data (`/srv/scriptorium` below). Plan for about 175 GB at 500,000 items with one PDF in five.
- Optional: an NVIDIA GPU (driver 560 or newer) with the NVIDIA Container Toolkit. Searching and donations work without one; embedding a large surveillance run needs one (see [GPU](#gpu)).

## Set up

```sh
git clone https://github.com/Rptkiddle/scriptorium.git /opt/scriptorium
cd /opt/scriptorium

sudo mkdir -p /srv/scriptorium/postgres /srv/scriptorium/data /srv/scriptorium/settings
sudo chown "$(id -u):$(id -g)" /srv/scriptorium/data /srv/scriptorium/settings

cp .env.example .env && chmod 600 .env
```

Fill in `.env`: `POSTGRES_PASSWORD` (`openssl rand -hex 24` makes one), `SCRIPTORIUM_UID` and `SCRIPTORIUM_GID` (`id -u`, `id -g`), `GIT_COMMIT` (`git rev-parse HEAD`). Then:

```sh
docker compose build cli
docker compose up -d db
docker compose run --rm cli migrate
docker compose run --rm cli model      # fetches the embedding model, once
docker compose up -d                   # starts the web service, the worker and GROBID
```

The web service listens on `127.0.0.1:8765` only. Put the machine's web server in front of it with HTTPS, admitting only the addresses that should reach it. With Caddy:

```
scriptorium.example.org {
    @outside not remote_ip 192.0.2.0/24
    respond @outside 403
    reverse_proxy 127.0.0.1:8765
}
```

Nothing is served without a member's login (see [Members and the login](#members-and-the-login)): `curl -i -X POST http://127.0.0.1:8765/mcp` answers 401 with a pointer to the login provider once the service runs. The server's address in a browser shows a page about Scriptorium, where members sign in with their lab account to see and search the collection (see [Signing in to the web page](#signing-in-to-the-web-page)).

On a btrfs disk, switch copy-on-write off for the database's folder while it is still empty: `sudo chattr +C /srv/scriptorium/postgres`.

The folder on the host holds:

| Folder | Contents | Inside the containers |
|---|---|---|
| `postgres/` | the database's files | `/var/lib/postgresql/data` |
| `data/` | PDFs (`pdfs/`), parsed extractions (`tei/`), run folders (`runs/`), backups, the embedding model | `/srv/scriptorium` |
| `settings/` | `settings.toml` | `/etc/scriptorium` |

## GPU

Every item and passage is embedded (turned into the vector that searching compares), and so is every search query. Without a GPU this runs on the CPU, which is enough for searching and for donations arriving one by one. Embedding a surveillance run of hundreds of thousands of items on the CPU takes weeks.

To use the machine's NVIDIA GPU, remove the `#` before `COMPOSE_FILE=compose.yaml:compose.gpu.yaml` in `.env` and run `docker compose up -d`. The web service and the worker then embed on the GPU; `docker compose logs server` names the device in its first lines.

The worker embeds what has no vector yet whenever no job waits, a portion at a time. `settings set embedding.when_idle off` pauses that, for instance to leave a shared GPU to others, and `on` resumes it; `embedding.batch_size` sets how many texts the model takes at once. Both take effect within a minute, without a restart.

A container that loses the GPU while it runs goes on embedding on the CPU until it is restarted. On machines where this happens, `scripts/gpu-check.sh` restarts the web service and the worker when they have lost the GPU and no job is running. Run it every hour from the crontab of an account that may run Docker:

```
10 * * * * /path/to/scriptorium/scripts/gpu-check.sh >> /srv/scriptorium/data/logs/gpu-check.log 2>&1
```

## Members and the login

Members log in through an OpenID Connect provider that your institution runs (Keycloak, for example). The server keeps no passwords and no secret for this login: a member's agent app logs them in at the provider and sends the provider's access token with each request, and the server checks it. Everyone the provider lets log in is a member, made at their first request and known only by the provider's identifier for the person; no name or email address is read or stored. Without a provider the server serves no one.

At the provider, create one public client for the members' agent apps:

| Setting | Value |
|---|---|
| Client authentication | Off (a public client), with PKCE required, method S256 |
| Flows | The standard flow (authorization code) only |
| Valid redirect URIs | One per agent app, exact: for Claude Code `http://localhost:<port>/callback` and `http://127.0.0.1:<port>/callback` on a port of your choice; for an app that logs in from its provider's servers, the callback address that app documents |
| Audience | A mapper that adds an audience of your choice (e.g. `scriptorium-api`) to the access token, so that a token issued for another application is not accepted here |
| Scopes | `offline_access` as an optional scope; no name or email scopes are needed. The server tells agent apps to ask for `openid offline_access` and nothing else: Keycloak refuses a login that asks for a scope the client does not have |

Then tell the server, on the host:

```sh
docker compose run --rm cli settings set login.issuer https://<provider>/realms/<realm>
docker compose run --rm cli settings set login.client_id <client ID>       # several: separated by spaces
docker compose run --rm cli settings set login.audience <audience>
docker compose run --rm cli settings set web.address https://scriptorium.example.org
```

`web.address` is the address members reach the server at; the links the server hands out (for accepting the notice, sending PDFs, fetching a collection as a file) start with it. Members connect their agent app to `<web.address>/mcp` (`docs/connect.md`).

A member is revoked with `members revoke <identifier>`: their login is refused from then on, although the provider still lets them log in.

## Signing in to the web page

The web page signs members in through the same login provider as their agent apps (`login.issuer`, e.g. Keycloak). Everyone the provider lets in may sign in, and becomes a member at the first sign-in; a person who signs in to the page and logs in with the client is one member, found by the provider's identifier for them. As for the client's login, the members table keeps no name: the page shows the person's name from the sign-in, kept with the session until it ends, and `members list` shows the provider's identifier. `members revoke <identifier>` refuses that member's sign-in, login and key. The page has its own client at the provider, a confidential one beside the client's public `scriptorium-client`: the browser only ever holds a session cookie, never a token.

In the realm, create a client (Clients → Create client):

| Setting | Value |
|---|---|
| Client type, Client ID | OpenID Connect, `scriptorium-web` |
| Client authentication | On (a confidential client) |
| Authentication flow | Standard flow only (no direct access grants, implicit flow, service accounts or device grant) |
| Root URL, Home URL | `https://scriptorium.example.org` |
| Valid redirect URIs | `https://scriptorium.example.org/auth/callback`, exactly, without a wildcard |
| Web origins | empty (the browser never calls Keycloak's endpoints itself) |
| Advanced → Proof Key for Code Exchange Code Challenge Method | `S256` |

Keep the default client scope `profile`, so the page can greet the person by name. Then take the secret from the client's Credentials tab and set, on the host:

```sh
docker compose run --rm cli settings set web.address https://scriptorium.example.org
docker compose run --rm cli settings set login.issuer https://<keycloak>/realms/<realm>   # if not set already
docker compose run --rm cli settings set web.client_id scriptorium-web
docker compose run --rm cli settings set web.client_secret <secret>
docker compose up -d --force-recreate server
```

The page can also sign in through a public client, such as the one agent apps use: add `https://scriptorium.example.org/auth/callback` to that client's redirect URIs, set `web.client_id` to it and leave `web.client_secret` empty. The sign-in then rests on PKCE alone. The page asks the provider for the person's identifier only; it shows a name when the client's default scopes carry one.

`web.callback` names another return address for the provider, for a client that knows the server under an address from which the browser is passed on to `<web.address>/auth/callback`. Leave it empty otherwise.

The server must be able to reach the issuer address (it fetches `<issuer>/.well-known/openid-configuration` at the first sign-in). Signing out ends the Scriptorium session only; the Keycloak session stays, so signing in again within it asks for no password. `web.session_hours` (default 12) sets how long a sign-in lasts.

## The admin menu

An admin runs the server from their own agent, without a terminal on the host. Make a member an admin with

```sh
docker compose run --rm cli members admin <name>      # --remove takes the mark away
```

Their agent app then lists six more tools, from its next connection on:

| Tool | What it does |
|---|---|
| `admin_overview` | The state of the server on one page: collection, PDF uploads, the schedule and the last runs, members and requests, disk space, changed settings |
| `admin_settings` | Show every setting with its value, default and explanation; change one |
| `admin_members` | Members with their activity; revoke one |
| `admin_venues` | The subscribed venues with the items held from each; subscribe, unsubscribe |
| `admin_runs` | Surveillance runs and backups: the next scheduled moment, the latest runs; start one now |
| `admin_jobs` | The worker's jobs and their failures; run a failed one again |

A request that would change something answers with a preview first and makes the change only when it is sent again with a confirmation, which the agent sends after the admin's yes. Every change is recorded with its value before and after (table `admin_log`); the overview shows the latest. The server refuses these requests to any member who is not an admin.

The menu holds what an admin does while the server runs. These stay with the admin command on the host: installing and repairing (`migrate`, `seed`, `load`, `restore`); the keys for outside sources, which would otherwise pass through an agent's conversation; the settings that say where the installation's parts are (`database.address`, `data.folder`, `backup.folder`, `grobid.address`, `web.address`), who is let in (`login.issuer`, `login.client_id`, `login.audience`) and how long backups are kept (`backup.days_kept`); and the admin mark itself. A login that falls into the wrong hands can therefore not make more admins, point the server at another login provider, or shorten the backups.

## Administer

Every admin command runs in a container of its own:

```sh
docker compose run --rm cli members list           # members, by the login's identifier
docker compose run --rm cli members admin <name>   # let a member use the admin menu
docker compose run --rm cli venues add "<name>" --adapter crossref --issn 1234-5678
docker compose run --rm cli venues import /srv/scriptorium/<list>.csv   # a venue list, surveilled through OpenAlex
docker compose run --rm cli backfill --all          # queue a surveillance run of every such journal since 2020
docker compose run --rm cli backfill --source-id S107737141   # or of named journals
docker compose run --rm cli fetch /srv/scriptorium/<list>.csv --out /srv/scriptorium/surveillance   # or: fetch the journals' papers to files first,
docker compose run --rm cli load /srv/scriptorium/surveillance --all     # then load the files in bulk
docker compose run --rm cli surveil                 # surveil the journals' recent papers now (see below)
docker compose run --rm cli jobs list
docker compose run --rm cli jobs retry <id>        # run a failed job again
docker compose run --rm cli settings show
docker compose run --rm cli settings set <name> <value>
```

The setting `collection.admitted_types` names the kinds of publication members may bring into the collection by a lookup, a .bib import or a PDF upload, as Crossref names them. By default these are journal articles, conference papers, preprints, reports, dissertations, peer reviews and standards. Books and book chapters can be added to the list; a publication of a kind that is not on it is never added, and the member's agent is told why. The licence of every item is read from OpenAlex, whatever brought the item in; an item without an open licence there is closed.

Three settings say who is given each layer of an item: `metadata.access` (the abstract; `open` by default), `extractions.access` (the passages; `closed` by default) and `reproductions.access` (held PDFs; `closed` by default). `open` gives the layer to every member. `closed` gives it to every member when the publication's licence is one that `licences.open` names, and otherwise only to a member who has demonstrated possession of the publication by uploading a reproduction of it. Title, authors, venue, year and identifiers always go to every member.

`limits.upload_pages` (500 by default) is the most pages an uploaded PDF may have; a longer PDF is not read, and the member is told why.

Three settings decide what happens to PDFs: `reproductions.download` (whether the server hands held PDFs to members), `reproductions.upload` (whether it accepts donated PDFs) and `reproductions.storage` (which PDFs it keeps once their extractions are made). The first two are `on` by default and take effect at once when set to `off`, for instance where licences do not allow members to receive PDFs. Extractions stay searchable either way.

`reproductions.storage` is `all` by default. With `open` the server keeps only the PDFs of publications with an open licence; with `off` it keeps none. A PDF that is not kept is deleted as soon as its passages are stored; the parsed text, the passages and the uploader's access stay, and the file's MD5 is remembered so that the same file is recognised later. Without the PDF a paper cannot be read again by a newer GROBID, and it cannot be downloaded. The setting applies to PDFs processed from then on. `scriptorium reproductions discard` reports the held PDFs the setting does not keep, and deletes them with `--apply`; a deleted PDF comes back only from a backup.

A venue list is a CSV file with the columns `openalex_id`, `journal` (the venue's name), `issns`, `publisher`, `coded_class` and, optionally, `category` and `subjects`. The category says what a venue is: `Journals` (the default), `Proceedings` or `Preprints`. Papers of a proceedings venue are stored as conference papers under the venue's name, are filed in the category Proceedings, and are exported as `@inproceedings`. Papers of a preprint server are stored as preprints under the server's name and are filed in the category Preprints; when the published paper arrives later from a journal or a proceedings venue, it takes the preprint's place. Journals of class `MIXED` are too broad to take whole (multidisciplinary journals), and only their papers whose primary topic OpenAlex places in its Social Sciences domain are admitted. The column `subjects` cuts any venue to the OpenAlex fields and subfields it names by their IDs, separated by semicolons (`33;1702` admits the field Social Sciences and the subfield Artificial Intelligence); it is meant for preprint servers that cover many disciplines. The surveillance needs an OpenAlex API key (`settings set sources.openalex_api_key <key>`). It admits research papers (OpenAlex types article, review, conference paper and software paper, and preprint for a preprint server) in English that are not retracted, and records each paper's OpenAlex work, so running it again adds only what is new. Each journal's counts are in its job's run folder (`runs/backfill/`).

For a first surveillance run of many journals, `fetch` and `load` do the same in two steps, much faster: `fetch` saves every listed journal's papers to files without touching the database, and `load` admits them in bulk under the same rules (counts in `runs/load/`). `load --abstracts <file>` fills in abstracts found elsewhere for papers OpenAlex has none for; the file holds one `{"doi": ..., "abstract": ...}` object per line. Loaded items get their vectors from the worker, which needs a GPU for a surveillance run of this size (see [GPU](#gpu)).

### Who may read extractions

Extractions (an item's passages and its PDF) is open to every member when its publication carries an open licence: a Creative Commons licence or a public-domain dedication, as OpenAlex records it for the publication's primary location. All other extractions are closed, including one whose licence OpenAlex does not name, one that is free to read without a licence, and one whose only licence is on another copy (a preprint of a published paper). A member reads a closed extractions after uploading a PDF of that publication. When the extractions is held already, the upload is checked against the publication like any other, is not stored again, and gives the member access. An item whose licence has not been read counts as closed.

The surveillance keeps each paper's licence as it admits the paper, and the extraction job asks OpenAlex for the licence of a publication that came from the registry when its first PDF arrives. `licences` covers items held before licences were kept: `licences --files <folder>` reads them from the files `fetch` wrote, and `licences --ask` asks OpenAlex for every item that still has none recorded (50 items to a request). The licence as read and the time it was read are kept per item (table `item_licences`), and each member's access to a closed extractions with how it was earned (table `extraction_access`).

### Scheduled surveillance

The surveillance keeps the collection current. The worker starts it itself, at the moments the settings `surveillance.day` and `surveillance.hour` name: one day of the week (Monday 03:00 by default), every day with `surveillance.day daily`, or never with `surveillance.day off`. The backup is written once a week, on the day the setting `backup.day` names (Monday by default; `off` switches it off), at the same hour and after the surveillance of that day. A worker that was not running at a moment starts what was due when it comes up, if no more than twelve hours have passed. `surveil` runs a surveillance run by hand, at once, and an admin can start one from the admin menu.

A surveillance run asks OpenAlex for every paper the listed journals published in the last 90 days (setting `surveillance.window_days`), and admits those that pass the same rules as the first surveillance run and are not yet held. The window is far wider than a week because OpenAlex lists some papers weeks after their publication date and fills in a paper's type, language and topic later still; a paper not admitted one week for a missing label is seen again the next. Papers surveilled before are recognised by their OpenAlex work and skipped, so the wide window costs little: the journals are asked for together, 50 to a request, and a run over two thousand journals takes minutes.

Recent papers without an abstract take the one OpenAlex has gained since, and are otherwise looked up at Scopus, ScienceDirect (Elsevier's papers, which it has from the day of publication) and Springer Nature where their keys are set (`sources.elsevier_api_key`, `sources.springer_api_key`). New items, and items whose abstract arrived, get their vectors from the worker.

`surveil --dry-run` fetches and counts without writing to the collection. Each run's counts per journal and totals are in its run folder (`runs/surveillance/`); a run stops asking once its cost passes the setting `surveillance.max_cost` (1 US dollar by default), and journals it could not read are named in the totals and covered by the next run. While a surveillance run runs, uploaded PDFs wait their turn: the worker does one job at a time.

The database's address and password come from `.env`; every other setting is in `settings/settings.toml`, shown and changed with the `settings` commands.

## Start from an existing personal library

A member who has used the personal version of Scriptorium can bring their library as the starting collection.

On the member's machine, with Zotero running:

```sh
scriptorium seed-export records.jsonl
```

This reads Zotero's local API and writes each item's bibliographic record, without tags, collections or notes. Copy `records.jsonl` and the personal version's `index.sqlite` to `/srv/scriptorium/data/seed/` on the server. Inside the container that folder is `/srv/scriptorium/seed/`:

```sh
docker compose run --rm cli seed /srv/scriptorium/seed/index.sqlite \
    --member <name> --records /srv/scriptorium/seed/records.jsonl
```

The import can be run again: items already present are skipped. Its report is in `/srv/scriptorium/data/runs/seed/`.

The PDFs come next. Copy the member's PDF folder (subfolders included) to `/srv/scriptorium/data/seed/pdfs/` and run

```sh
docker compose run --rm cli seed-files /srv/scriptorium/seed/pdfs
```

Each PDF whose extractions the import brought is recognised by its content and stored with its annotations and file metadata removed; other files are left alone, and nothing is parsed again. It can be stopped and run again. The personal version's parsed texts (its `tei/` folder) can be copied to `/srv/scriptorium/data/tei/`, so passages can later be cut again without GROBID.

## Clean passages

`docker compose run --rm cli passages clean-stamps` reports which stored passages hold a publisher's download stamp ("Downloaded from … by … on <date>"); with `--apply` it removes the stamps, deletes passages that held nothing else, and makes new vectors for the rest. Every change is recorded in its run folder (`runs/clean-stamps/`), which therefore holds the removed stamps. New extractions are cut without stamps.

## Back up and restore

```sh
docker compose run --rm cli backup
```

writes a backup to the backup folder (setting `backup.folder`, by default `/srv/scriptorium/data/backups` on the host): every table of the database under `runs/<date-time>/`, and one copy of the held PDFs and the parsed extractions under `files/`, to which each backup adds what is new. The server keeps running meanwhile. Backups older than `backup.days_kept` days (14) are removed; the newest always stays. The worker writes a backup every week, directly after the surveillance (see [Weekly surveillance](#weekly-surveillance)); the command above writes one by hand, and an admin can start one from the admin menu.

The backup holds what the database holds, the usage log and members' collections included, for as long as backups are kept. Not in it: donations still waiting to be processed, run folders, the embedding model, `.env` and the settings file. A PDF removed from the collection stays under `files/` until it is deleted there. The backup folder is on the same machine as the data; copy it elsewhere to survive the loss of the machine.

```sh
docker compose run --rm cli restore latest
```

fills an empty database and an empty data folder from the newest backup (or the one named, e.g. `2026-11-13-033000`), and checks every table's row count against what the backup recorded. It refuses a database that holds tables. To try a restore beside the running server, create a second database and restore into it and a spare folder:

```sh
docker compose exec db createdb -U scriptorium restore_test
docker compose run --rm cli restore latest --database-name restore_test --data-folder /srv/scriptorium/restore_test
```

## Update

```sh
git pull
docker compose build cli
docker compose up -d
```

`docker compose up -d` also starts any container added since the last update (for instance `worker` and `grobid`).

The web service brings the schema up to date when it starts.
