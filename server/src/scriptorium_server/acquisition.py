"""Acquisition: obtaining the text of items from sources that publish it
in machine-readable form, and making extractions from it. No PDF is
fetched and nothing is asked of a publisher's website.

THE WEEKLY RUN (run(); the job "acquisition", queued after the
surveillance) looks for a text for every item that has none, and for a
later version of a text retrieved earlier (extractions.takes()):

1. PubMed Central (sources/pmc.py): PMC's identifier table is matched
   against the items' DOIs; each matching article's JATS XML is fetched
   from PMC's open-data bucket and read (readers/jats.py). A retracted
   article is not taken.
2. Semantic Scholar (sources/s2orc.py): the diffs of the dataset s2orc_v2
   from the release processed last to the latest one are read as they
   download; a record whose DOI or arXiv ID is an item's is read
   (readers/s2orc.py). Records the dataset withdrew lose their
   extractions here too. Needs the setting sources.s2_api_key and a
   starting release (start_from(); the loading of the backfill sets it).

Each text's version is recorded in OpenAlex's terms: from PMC,
acceptedVersion for an author manuscript and publishedVersion otherwise;
from Semantic Scholar by where the parsed copy stood: submittedVersion
for an arXiv copy or a preprint item's own DOI, publishedVersion for the
item's own DOI, PMC or the ACL Anthology, none for another host.

Every item with an identifier is looked for, whatever its licence: who
may read the extractions is decided at each request (access.py). An
article not found at PMC is looked for again after `retry_days`.

The passages are stored without vectors; the worker embeds them when it
is idle (embedding.embed_pending).

LOADING PREPARED TEXTS (load_prepared()): texts cut into passages and
embedded elsewhere, in the folders texts/, passages/ and vectors/ that
the preparation of a backfill writes.
"""

import csv
import gzip
import json
import re
import struct
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import psycopg
import requests

from scriptorium_server import extractions
from scriptorium_server.passages import EmptyBody
from scriptorium_server.readers import jats
from scriptorium_server.readers import s2orc as s2orc_reader
from scriptorium_server.sources import apis, hosts, pmc, s2orc

RELEASE = "s2orc_release"   # the name, in the table meta, of the release processed last
WORKERS = 4                 # texts fetched at once
STREAMS = 6                 # files of a diff read at once


# --- which items are looked for -----------------------------------------------------


class Wanted:
    """The items a text is looked for: by DOI and by arXiv ID (their own
    and those of the preprints recorded on them), each with its key, its
    type and the version of the text it holds (None: it holds none)."""

    def __init__(self, conn: psycopg.Connection):
        rows = conn.execute(
            "SELECT i.key, i.type, lower(i.doi) AS doi, lower(i.arxiv_id) AS arxiv, i.other_ids,"
            " e.version, (e.item IS NOT NULL) AS held FROM items i"
            " LEFT JOIN extractions e ON e.item = i.key"
            " WHERE (i.doi IS NOT NULL OR i.arxiv_id IS NOT NULL OR i.other_ids <> '[]')"
            " AND (e.item IS NULL OR (e.source <> 'upload'"
            "      AND e.version IS DISTINCT FROM 'publishedVersion'))").fetchall()
        conn.commit()
        self.by_doi: dict[str, tuple] = {}
        self.by_arxiv: dict[str, tuple] = {}
        self._names: dict[str, list] = {}   # item key -> where it stands in the two tables
        for r in rows:
            held = {"source": "", "version": r["version"]} if r["held"] else None
            item = (r["key"], r["type"], held)
            if r["doi"]:
                self._put(self.by_doi, r["doi"], item)
            if r["arxiv"]:
                self._put(self.by_arxiv, r["arxiv"], item)
            for other in r["other_ids"] or []:  # the item's recorded preprints
                kind, _, value = str(other).partition(":")
                target = self.by_doi if kind == "doi" else self.by_arxiv if kind == "arxiv" else None
                if target is not None and value and value.lower() not in target:
                    self._put(target, value.lower(), (*item, "preprint"))

    def _put(self, table: dict, ident: str, item: tuple) -> None:
        table[ident] = item
        self._names.setdefault(item[0], []).append((table, ident))

    def took(self, key: str, version: str | None) -> None:
        """An item got a text in this run: later copies are judged against it."""
        held = {"source": "", "version": version}
        for table, ident in self._names.get(key, []):
            item = table[ident]
            table[ident] = (item[0], item[1], held, *item[3:])


def _missed(conn: psycopg.Connection, source: str, retry_days: int) -> set[str]:
    """The items not found at the source within the last retry_days days."""
    rows = conn.execute("SELECT item FROM acquisition_misses WHERE source = %s"
                        " AND at > now() - make_interval(days => %s)", (source, retry_days))
    return {r["item"] for r in rows}


def _miss(conn: psycopg.Connection, key: str, source: str, reason: str) -> None:
    conn.execute("INSERT INTO acquisition_misses (item, source, reason) VALUES (%s, %s, %s)"
                 " ON CONFLICT (item, source) DO UPDATE SET reason = EXCLUDED.reason, at = now()",
                 (key, source, reason))


class Sources:
    """The texts as the sources gave them, gzipped, under <data>/sources/,
    so that passages can be cut again without asking the source."""

    def __init__(self, directory: Path | None):
        self.dir = directory

    def put(self, source: str, name: str, content: bytes) -> None:
        if self.dir is None:
            return
        folder = self.dir / source / name[-2:]
        folder.mkdir(parents=True, exist_ok=True)
        part = folder / f"{name}.gz.part"
        part.write_bytes(gzip.compress(content))
        part.replace(folder / f"{name}.gz")


# --- PubMed Central ------------------------------------------------------------------


def from_pmc(conn: psycopg.Connection, session: requests.Session, wanted: Wanted, counts: dict,
             *, retry_days: int = 30, most: int | None = None, kept: Sources | None = None,
             report=print) -> None:
    """Step 1 of the weekly run."""
    missed = _missed(conn, "pmc", retry_days)
    conn.commit()
    look = {doi for doi, item in wanted.by_doi.items()
            if item[0] not in missed and extractions.takes(item[2], "acceptedVersion")}
    pairs = []
    for doi, pmcid in pmc.ids(session, look):
        pairs.append((doi, pmcid))
        if most is not None and len(pairs) >= most:
            counts["pmc left for the next run"] = "yes"
            break
    report(f"PMC: {len(pairs)} of {len(look)} items looked for are in PMC's identifier table")

    def one(pair):
        try:
            return pair, pmc.fetch(session, pair[1]), None
        except hosts.Stopped:
            raise
        except Exception as exc:  # noqa: BLE001 — one article must not stop the run
            return pair, None, type(exc).__name__

    with ThreadPoolExecutor(WORKERS) as pool:
        for (doi, pmcid), copy, error in pool.map(one, pairs):
            key, _, held = wanted.by_doi[doi][:3]
            if error:
                counts[f"pmc error {error}"] = counts.get(f"pmc error {error}", 0) + 1
                continue
            reason = ("not in the bucket" if copy is None else "retracted" if copy.retracted
                      else None if extractions.takes(held, copy.version) else "no later version")
            if reason is None:
                try:
                    found = jats.passages(copy.xml)
                except EmptyBody:
                    reason = "no body text"
                except Exception:  # noqa: BLE001 — XML that cannot be read
                    reason = "unreadable"
            if reason:
                _miss(conn, key, "pmc", reason)
                counts[f"pmc {reason}"] = counts.get(f"pmc {reason}", 0) + 1
            else:
                extractions.store(conn, key, found, source="pmc", format="jats",
                                  source_id=copy.source_id, version=copy.version,
                                  copy_licence=copy.licence)
                (kept or Sources(None)).put("pmc", f"{copy.source_id}.xml", copy.xml)
                wanted.took(key, copy.version)
                counts["pmc texts"] = counts.get("pmc texts", 0) + 1
                counts["passages"] = counts.get("passages", 0) + len(found)
            conn.commit()


# --- Semantic Scholar ----------------------------------------------------------------


def version_of(url: str, item_type: str, through_preprint: bool) -> str | None:
    """The version of the work a Semantic Scholar record was parsed from,
    by where the copy stood (see the module docstring)."""
    if "arxiv.org" in url:
        return "submittedVersion"
    if "doi.org" in url:
        return "submittedVersion" if item_type == "preprint" or through_preprint else "publishedVersion"
    if "pmc.ncbi" in url or "aclanthology.org" in url:
        return "publishedVersion"
    return None


def start_from(conn: psycopg.Connection, release: str) -> None:
    """Record the Semantic Scholar release that has been processed, so the
    next run asks for the diffs after it. Committed here."""
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", release):
        raise ValueError(f"a release is a date like 2026-12-08, not {release!r}")
    conn.execute("INSERT INTO meta (name, value) VALUES (%s, %s)"
                 " ON CONFLICT (name) DO UPDATE SET value = EXCLUDED.value", (RELEASE, release))
    conn.commit()


def last_release(conn: psycopg.Connection) -> str | None:
    row = conn.execute("SELECT value FROM meta WHERE name = %s", (RELEASE,)).fetchone()
    conn.commit()
    return row["value"] if row else None


def _matching(session: requests.Session, url: str, wanted: Wanted) -> list[bytes]:
    """The lines of one update file whose DOI or arXiv ID is a wanted item's."""
    found = []
    for line in s2orc.lines(session, url):
        doi, arxiv = s2orc.identifiers(line)
        if (doi and doi in wanted.by_doi) or (arxiv and arxiv in wanted.by_arxiv):
            found.append(line)
    return found


def take_record(conn: psycopg.Connection, record: dict, release: str, wanted: Wanted,
                counts: dict, kept: Sources | None = None) -> None:
    """Make an item's extractions from one Semantic Scholar record, when
    the item takes it."""
    ids = (record.get("openaccessinfo") or {}).get("externalids") or {}
    doi, arxiv = s2orc.norm(ids)
    item = wanted.by_doi.get(doi) or wanted.by_arxiv.get(arxiv)
    if item is None:
        return
    key, item_type, held = item[:3]
    url, licence = s2orc.copy_of(record)
    version = version_of(url, item_type, through_preprint=len(item) > 3)
    if not extractions.takes(held, version):
        counts["s2orc no later version"] = counts.get("s2orc no later version", 0) + 1
        return
    try:
        found = s2orc_reader.passages(record)
    except EmptyBody:
        counts["s2orc no body text"] = counts.get("s2orc no body text", 0) + 1
        return
    except Exception:  # noqa: BLE001 — a record that cannot be read
        counts["s2orc unreadable"] = counts.get("s2orc unreadable", 0) + 1
        return
    extractions.store(conn, key, found, source="s2orc", format="s2orc",
                      source_id=f"{record.get('corpusid')}@{release}", version=version,
                      copy_licence=licence)
    wanted.took(key, version)
    counts["s2orc texts"] = counts.get("s2orc texts", 0) + 1
    counts["passages"] = counts.get("passages", 0) + len(found)
    if kept is not None:
        kept.put("s2orc", f"{record.get('corpusid')}.json", json.dumps(record).encode())
    conn.commit()


def from_s2orc(conn: psycopg.Connection, session: requests.Session, wanted: Wanted, counts: dict,
               *, kept: Sources | None = None, report=print) -> None:
    """Step 2 of the weekly run."""
    last = last_release(conn)
    if last is None:
        counts["s2orc"] = "skipped: no starting release recorded"
        return
    if not apis.s2_headers():
        counts["s2orc"] = "skipped: no Semantic Scholar key (sources.s2_api_key)"
        return
    latest = s2orc.latest_release(session)
    if latest <= last:
        counts["s2orc"] = f"nothing new since release {last}"
        return
    for diff in s2orc.diffs(session, last, latest):
        updates, deletes = diff.get("update_files") or [], diff.get("delete_files") or []
        report(f"Semantic Scholar: release {diff.get('to_release')}, {len(updates)} update files")
        with ThreadPoolExecutor(STREAMS) as pool:
            for found in pool.map(lambda url: _matching(session, url, wanted), updates):
                for line in found:
                    take_record(conn, json.loads(line), str(diff.get("to_release")), wanted,
                                counts, kept)
        withdrawn = [cid for url in deletes for cid in s2orc.corpus_ids(session, url)]
        for start in range(0, len(withdrawn), 10_000):
            rows = conn.execute(
                "SELECT item FROM extractions WHERE source = 's2orc'"
                " AND split_part(source_id, '@', 1) = ANY(%s)",
                ([str(c) for c in withdrawn[start:start + 10_000]],)).fetchall()
            for r in rows:
                extractions.remove(conn, r["item"])
                counts["s2orc withdrawn"] = counts.get("s2orc withdrawn", 0) + 1
        start_from(conn, str(diff.get("to_release")))  # this release is done; commits
    counts["s2orc"] = f"read to release {latest}"


# --- the run -----------------------------------------------------------------------


def run(conn: psycopg.Connection, *, sources: tuple[str, ...] = ("pmc", "s2orc"),
        retry_days: int = 30, most: int | None = None, data: Path | None = None,
        session: requests.Session | None = None, report=print) -> dict:
    """One run over the named sources; returns the counts. A source that
    refuses the server ends its step (the others still run); the stops and
    the day's request counts are saved at the end."""
    session = session or apis.http_session("acquisition")
    hosts.load(conn)
    wanted = Wanted(conn)
    counts: dict = {"items looked for": len({i[0] for i in wanted.by_doi.values()}
                                            | {i[0] for i in wanted.by_arxiv.values()})}
    kept = Sources(data / "sources" if data else None)
    steps = {"pmc": lambda: from_pmc(conn, session, wanted, counts, retry_days=retry_days,
                                     most=most, kept=kept, report=report),
             "s2orc": lambda: from_s2orc(conn, session, wanted, counts, kept=kept, report=report)}
    try:
        for name in sources:
            try:
                steps[name]()
            except hosts.Stopped as exc:
                conn.rollback()
                counts[name] = f"stopped: {exc}"
            except (requests.RequestException, RuntimeError) as exc:
                conn.rollback()
                counts[name] = f"stopped ({type(exc).__name__})"  # the message may hold a key
    finally:
        conn.rollback()
        hosts.save(conn)
    return counts


def summary(counts: dict) -> str:
    texts = counts.get("pmc texts", 0) + counts.get("s2orc texts", 0)
    rest = "; ".join(f"{k} {v}" for k, v in counts.items()
                     if k not in ("pmc texts", "s2orc texts", "passages", "items looked for"))
    return (f"{texts} texts ({counts.get('pmc texts', 0)} PMC, {counts.get('s2orc texts', 0)}"
            f" Semantic Scholar), {counts.get('passages', 0)} passages; looked for"
            f" {counts['items looked for']} items" + (f"; {rest}" if rest else ""))


# --- loading prepared texts --------------------------------------------------------------


class _HalfVec:
    """A vector in pgvector's binary form for the type halfvec."""
    __slots__ = ("data",)

    def __init__(self, row):
        self.data = struct.pack(">HH", len(row), 0) + row.astype(">f2").tobytes()


def _register_halfvec(conn: psycopg.Connection) -> None:
    from psycopg.adapt import Dumper
    from psycopg.pq import Format
    from psycopg.types import TypeInfo

    info = TypeInfo.fetch(conn, "halfvec")
    if info is None:
        raise RuntimeError("the database has no type halfvec")
    info.register(conn)

    class Dump(Dumper):
        format = Format.BINARY
        oid = info.oid

        def dump(self, obj):
            return obj.data

    conn.adapters.register_dumper(_HalfVec, Dump)


def _keys(conn: psycopg.Connection, idents: list[str]) -> dict[str, tuple[str, dict | None]]:
    """identifier ("10.1/x" or "arxiv:2301.00001") -> (item key, its
    extractions record or None), for the identifiers the collection holds."""
    dois = [i for i in idents if not i.startswith("arxiv:")]
    arxivs = [i[6:] for i in idents if i.startswith("arxiv:")]
    found: dict[str, tuple] = {}
    for column, values, prefix in (("doi", dois, ""), ("arxiv_id", arxivs, "arxiv:")):
        rows = conn.execute(
            f"SELECT lower(i.{column}) AS ident, i.key, e.source, e.version, (e.item IS NOT NULL) AS held"
            f" FROM items i LEFT JOIN extractions e ON e.item = i.key"
            f" WHERE lower(i.{column}) = ANY(%s)", (values,)).fetchall() if values else []
        for r in rows:
            found[prefix + r["ident"]] = (
                r["key"], {"source": r["source"], "version": r["version"]} if r["held"] else None)
    return found


def _part_number(path: Path) -> int:
    return int(re.search(r"part-(\d+)", path.name).group(1))


def load_prepared(conn: psycopg.Connection, folder: Path, *, first: int = 0, last: int | None = None,
                  most: int | None = None, skip: frozenset[str] = frozenset(),
                  report=print) -> dict:
    """Load prepared texts with their passages and vectors (the layout the
    module docstring names): parts `first` to `last`, at most `most`
    texts. A text is loaded when its identifier names an item, the item
    takes that version (extractions.takes()) and the identifier is not in
    `skip`. A passage without a prepared vector is stored as an artefact,
    as it was left out of the embedding for holding no prose. One part is
    one transaction, so a stopped load is taken up again with `first`."""
    import numpy

    _register_halfvec(conn)
    counts = {"texts": 0, "passages": 0, "no such item": 0, "held already": 0, "skipped": 0,
              "parts": 0}
    names = sorted((folder / "texts").glob("part-*.csv"), key=_part_number)
    for path in names:
        number = _part_number(path)
        if number < first or (last is not None and number > last):
            continue
        if most is not None and counts["texts"] >= most:
            break
        stem = path.name.removesuffix(".csv")
        with open(path, newline="") as f:
            texts = {row["item"]: row for row in csv.DictReader(f)}
        ids = numpy.load(folder / "vectors" / f"{stem}.ids.npy")
        vectors = numpy.load(folder / "vectors" / f"{stem}.npy", mmap_mode="r")
        if len(ids) != len(vectors):
            raise ValueError(f"{stem}: {len(ids)} ids for {len(vectors)} vectors")
        order = numpy.argsort(ids)
        sorted_ids = ids[order]
        held = _keys(conn, list(texts))
        chosen: dict[str, str] = {}
        for ident, row in texts.items():
            key, existing = held.get(ident, (None, None))
            if ident in skip:
                counts["skipped"] += 1
            elif key is None:
                counts["no such item"] += 1
            elif not extractions.takes(existing, row["version"] or None):
                counts["held already"] += 1
            elif most is not None and counts["texts"] + len(chosen) >= most:
                break
            else:
                chosen[ident] = key
        keys = list(chosen.values())
        conn.execute("DELETE FROM passages WHERE item = ANY(%s)", (keys,))
        n = 0
        with conn.cursor().copy(
                "COPY passages (item, idx, part, pages, section, text, artefact, embedding)"
                " FROM STDIN (FORMAT BINARY)") as copy:
            copy.set_types(["text", "int4", "text", "text", "text", "text", "bool", "halfvec"])
            with gzip.open(folder / "passages" / f"{stem}.jsonl.gz", "rt") as f:
                for line in f:
                    p = json.loads(line)
                    key = chosen.get(p["item"])
                    if key is None:
                        continue
                    at = int(numpy.searchsorted(sorted_ids, p["id"]))
                    has = at < len(sorted_ids) and sorted_ids[at] == p["id"]
                    copy.write_row((key, p["n"], p["part"], "", p["section"], p["text"],
                                    not has, _HalfVec(vectors[order[at]]) if has else None))
                    n += 1
        for ident, key in chosen.items():
            row = texts[ident]
            conn.execute(
                "INSERT INTO extractions (item, source, source_id, format, version, copy_licence)"
                " VALUES (%s, %s, %s, %s, %s, %s) ON CONFLICT (item) DO UPDATE SET"
                " source = EXCLUDED.source, source_id = EXCLUDED.source_id,"
                " format = EXCLUDED.format, version = EXCLUDED.version,"
                " copy_licence = EXCLUDED.copy_licence, obtained_at = now()",
                (key, row["source"], row["source_id"],
                 "jats" if row["source"] == "pmc" else "s2orc", row["version"] or None,
                 row["copy_licence"]))
        conn.execute("UPDATE items SET has_extractions = true WHERE key = ANY(%s)"
                     " AND NOT has_extractions", (keys,))
        conn.commit()
        counts["texts"] += len(chosen)
        counts["passages"] += n
        counts["parts"] += 1
        report(f"{stem}: {len(chosen)} texts, {n} passages"
               f" (in all {counts['texts']} texts, {counts['passages']} passages)")
    return counts
