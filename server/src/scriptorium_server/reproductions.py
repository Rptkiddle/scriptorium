"""Files on the server side: receiving a uploaded PDF, serving a held PDF,
the list of what is held, and a member's upload progress.

An uploaded PDF is received in one request and processed later: the PDF goes
to the holding area under a name the server makes, an extraction job
(extraction.process) is queued, and the reply comes at once. The member
follows it with upload progress, which shows only their own uploads.

"Held" means a PDF stored on the server (table `reproductions`). An item can have
extractions without a held PDF: the seed import brings passages before
their PDFs, and the setting reproductions.storage decides which PDFs are kept
once their extractions are made. The MD5 of a PDF that is not held is
remembered in `reproduction_fingerprints`, so the same file is recognised later.
"""

import uuid
from pathlib import Path

import psycopg

from scriptorium_server import access, jobs
from scriptorium_server.reproduction_store import ReproductionStore
from scriptorium_server.identity import classify

PDF_MAGIC = b"%PDF-"


class NotHeld(LookupError):
    """No PDF is held for the item asked for."""


class Closed(PermissionError):
    """The item's PDF is held, and the member may not read its extractions."""


def receive(conn: psycopg.Connection, data: bytes, member: int, holding: Path,
            identifier: str | None = None, item: str | None = None) -> dict:
    """Put a uploaded PDF in the holding area and queue its extraction job;
    returns {"upload": job id, "status": "waiting"}. ValueError for a file
    that is not a PDF or an identifier that is not a DOI or arXiv ID."""
    if not data.startswith(PDF_MAGIC):
        raise ValueError("the file is not a PDF")
    payload: dict = {}
    if item:
        payload["item"] = item
    elif identifier:
        kind, value = classify(identifier)
        if kind not in ("doi", "arxiv"):
            raise ValueError(f"{identifier!r} is not a DOI or arXiv ID")
        payload["identifier"] = f"arxiv:{value}" if kind == "arxiv" else value
    holding.mkdir(parents=True, exist_ok=True)
    path = holding / f"{uuid.uuid4().hex}.pdf"
    path.write_bytes(data)
    payload["file"] = str(path)
    job_id = jobs.enqueue(conn, "extraction", payload, member)
    return {"upload": job_id, "status": "waiting"}


def held(conn: psycopg.Connection) -> dict:
    """Every item with a held PDF: key, DOI, arXiv ID and the MD5 of each PDF
    as uploaded, so a client can tell locally what it need not send."""
    rows = conn.execute(
        "SELECT i.key, i.doi, i.arxiv_id, array_agg(DISTINCT f.source_md5)"
        " FILTER (WHERE f.source_md5 IS NOT NULL) AS md5s FROM reproductions f"
        " JOIN items i ON i.key = f.item GROUP BY i.key, i.doi, i.arxiv_id ORDER BY i.key"
    ).fetchall()
    return {"count": len(rows), "items": [
        {"key": r["key"], "doi": r["doi"], "arxiv_id": r["arxiv_id"], "md5": r["md5s"] or []}
        for r in rows]}


def held_file(conn: psycopg.Connection, key: str, store: ReproductionStore,
              member: int | None = None) -> dict:
    """The held PDF of an item (key or citation key): {"key", "citation_key",
    "path", "sha256", "bytes"}. NotHeld when there is none; Closed when the
    member may not read the item's extractions (access.py)."""
    row = conn.execute(
        "SELECT i.key, i.citation_key, i.has_extractions, f.sha256, f.bytes FROM items i"
        " LEFT JOIN reproductions f ON f.item = i.key WHERE i.key = %(k)s OR i.citation_key = %(k)s"
        " ORDER BY f.uploaded_at LIMIT 1", {"k": key}).fetchone()
    if row is None:
        raise NotHeld(f"no item with key or citation key {key!r}")
    if row["sha256"] is None:
        raise NotHeld(f"no PDF is held for {key}" + (
            " (its extractions are held; the PDF itself has not been donated yet)"
            if row["has_extractions"] else ""))
    if not access.may_receive_reproduction(conn, row["key"], member):
        raise Closed(f"the PDF of {key} is held, and its publication carries no open licence:"
                     " it is available to members who uploaded a PDF of it")
    path = store.path(row["sha256"])
    if not path.exists():
        raise NotHeld(f"the PDF of {key} is recorded but missing from the file store;"
                      " please tell the server's administrator")
    return {"key": row["key"], "citation_key": row["citation_key"], "path": path,
            "sha256": row["sha256"], "bytes": row["bytes"]}


def discard(conn: psycopg.Connection, store: ReproductionStore, storage: str,
            apply: bool = False) -> dict:
    """Delete the held PDFs the setting reproductions.storage does not keep
    (extraction.keeps): {"held", "discard", "bytes", "kept_without_extractions",
    "deleted"}. Only the PDF goes: the item's passages, its parsed text and
    members' access stay, and the PDF's MD5 is remembered in reproduction_fingerprints.
    A PDF whose item has no extractions is kept, since it is all there is of
    it. Without `apply` nothing changes. Safe to run twice."""
    from scriptorium_server.extraction import keeps

    rows = conn.execute(
        "SELECT f.sha256, f.item, f.bytes, f.source_md5, i.has_extractions FROM reproductions f"
        " JOIN items i ON i.key = f.item ORDER BY f.sha256").fetchall()
    out = {"held": len(rows), "discard": 0, "bytes": 0, "kept_without_extractions": 0, "deleted": 0}
    for row in rows:
        if keeps(conn, row["item"], storage):
            continue
        if not row["has_extractions"]:
            out["kept_without_extractions"] += 1
            continue
        out["discard"] += 1
        out["bytes"] += row["bytes"]
        if not apply:
            continue
        if row["source_md5"]:
            conn.execute("INSERT INTO reproduction_fingerprints (md5, item) VALUES (%s, %s)"
                         " ON CONFLICT DO NOTHING", (row["source_md5"], row["item"]))
        conn.execute("DELETE FROM reproductions WHERE sha256 = %s", (row["sha256"],))
        conn.commit()  # the record first: a file left behind is harmless, a record without one is not
        store.path(row["sha256"]).unlink(missing_ok=True)
        out["deleted"] += 1
    return out


def _state(row: dict) -> tuple[str, str | None]:
    """An upload's state as the member sees it, and its result."""
    if row["status"] in ("waiting", "running"):
        return ("waiting" if row["status"] == "waiting" else "processing"), None
    if row["status"] == "failed":
        error = row["error"] or ""
        if error.startswith("Rejected:"):
            return "rejected", error.removeprefix("Rejected:").strip()
        return "failed", ("the server could not process it this time (for instance, its PDF"
                          " reader was not answering); the server's administrator can run it"
                          " again")
    summary = row["summary"] or ""
    state = summary.split(":", 1)[0] if ":" in summary else "done"
    return (state if state in ("stored", "already held") else "done"), summary


def pdf_uploads(conn: psycopg.Connection, member: int, count: int = 50, offset: int = 0) -> dict:
    """The member's own PDF uploads, newest first: {"total", "uploads": [{
    "upload", "state", "identifier", "item", "received", "finished",
    "result"}]}. States: waiting, processing, stored, already held,
    rejected, failed."""
    total = conn.execute("SELECT count(*) AS n FROM jobs WHERE kind = 'extraction' AND member = %s",
                         (member,)).fetchone()["n"]
    rows = conn.execute(
        "SELECT id, status, payload, error, summary, created_at, finished_at FROM jobs"
        " WHERE kind = 'extraction' AND member = %s ORDER BY id DESC LIMIT %s OFFSET %s",
        (member, count, offset)).fetchall()
    out = []
    for r in rows:
        state, result = _state(r)
        payload = r["payload"] or {}
        out.append({"upload": r["id"], "state": state,
                    "identifier": payload.get("identifier"),
                    "item": payload.get("resolved") or payload.get("item"),
                    "received": r["created_at"].isoformat(timespec="seconds"),
                    "finished": r["finished_at"].isoformat(timespec="seconds")
                    if r["finished_at"] else None,
                    "result": result})
    return {"total": total, "uploads": out}
