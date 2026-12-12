"""Embedding of item texts (title and abstract) and passages, and the two
functions that fill the vectors still missing in the database.

Documents are encoded plain; queries carry the model's instruction prompt
(the asymmetric scheme the model is trained for). Model and dimension are
fixed here because every stored vector depends on them: changing either
means embedding the whole collection again.
"""

import hashlib
import math
import os
import re
import threading
import time

import psycopg

MODEL = "Qwen/Qwen3-Embedding-0.6B"
# Matryoshka truncation: vectors are cut to this many dimensions before
# normalisation.
DIM = 256

_QUERY_PROMPT = (
    "Instruct: Given a research question, retrieve relevant passages from"
    " academic papers that help answer the question\nQuery: "
)
_ITEM_QUERY_PROMPT = (
    "Instruct: Given a research topic or question, retrieve library items"
    " (papers, books, reports) relevant to it\nQuery: "
)


class Embedder:
    """What the rest of the server asks of an embedder: vectors of DIM
    numbers, unit length, for documents and for queries."""

    revision = ""  # the model's revision; "" when the embedder has none

    def embed(self, texts: list[str], batch_size: int = 32) -> list[list[float]]:
        """One vector per document text (an item's title and abstract, or a
        passage), in the texts' order; the model takes batch_size at once."""
        raise NotImplementedError

    def embed_query(self, text: str, kind: str = "passages") -> list[float]:
        """The vector of a search query, for searching "passages" or "items"."""
        raise NotImplementedError


class FakeEmbedder(Embedder):
    """A deterministic stand-in for tests: each word adds weight to one of
    the DIM dimensions, so texts sharing words have nearby vectors. No model."""

    def _vector(self, text: str) -> list[float]:
        vector = [0.0] * DIM
        for word in re.findall(r"\w+", text.lower()):
            vector[int.from_bytes(hashlib.sha256(word.encode()).digest()[:4], "big") % DIM] += 1.0
        norm = math.sqrt(sum(x * x for x in vector)) or 1.0
        if norm == 1.0 and not any(vector):
            vector[0] = 1.0
        return [x / norm for x in vector]

    def embed(self, texts: list[str], batch_size: int = 32) -> list[list[float]]:
        return [self._vector(text) for text in texts]

    def embed_query(self, text: str, kind: str = "passages") -> list[float]:
        return self._vector(text)


class RealEmbedder(Embedder):
    """The embedding model, through sentence-transformers, on the GPU when
    there is one, else on the CPU.

    The model loads on first use and can be unloaded when idle (unload();
    the next encode reloads it). A GPU that stops answering (a container
    can lose its GPU while it runs) does not stop the embedder: the model
    is loaded again on the CPU and the texts are encoded there. The process
    then stays on the CPU; a restart brings it back to the GPU.
    """

    def __init__(self, model_name: str = MODEL, truncate_dim: int | None = DIM,
                 revision: str | None = None, device: str | None = None):
        """`revision` fixes the model revision to load (the one that made
        the collection's vectors); without it, the revision in the local
        cache is used. `device` is "cuda", "mps" or "cpu"; without it, the
        SCRIPTORIUM_DEVICE environment variable, else the best present."""
        self.model_name = model_name
        self.truncate_dim = truncate_dim
        self.device = device or os.environ.get("SCRIPTORIUM_DEVICE") or None
        self._model = None
        self._revision: str | None = revision or None
        self.last_used: float = 0.0
        # Model inference on MPS is not thread-safe; all encode calls are
        # serialized. Documents encode in sub-batches so a concurrent query
        # embed waits at most one sub-batch, not a whole paper.
        self._lock = threading.Lock()

    def _best_device(self) -> str:
        import torch

        if torch.cuda.is_available():
            return "cuda"
        if torch.backends.mps.is_available():
            return "mps"
        return "cpu"

    def _load(self, device: str):
        """The model on the device."""
        # Load from the local HF cache without network checks: the hub
        # freshness ping can hang indefinitely on flaky connections.
        # Set SCRIPTORIUM_HF_ONLINE=1 to allow a first-time model download.
        if os.environ.get("SCRIPTORIUM_HF_ONLINE", "") not in {"1", "true"}:
            os.environ.setdefault("HF_HUB_OFFLINE", "1")

        from sentence_transformers import SentenceTransformer

        try:
            # truncate_dim relies on the model's Matryoshka training:
            # vectors are cut to the leading dimensions, then normalised.
            return SentenceTransformer(
                self.model_name, device=device, truncate_dim=self.truncate_dim,
                revision=self._revision or None,
            )
        except OSError as exc:
            raise RuntimeError(
                f"Embedding model {self.model_name!r} not found in the local"
                " HF cache. Run once with SCRIPTORIUM_HF_ONLINE=1 to download it."
            ) from exc

    @property
    def model(self):
        if self._model is None:
            self.device = self.device or self._best_device()
            self._model = self._load(self.device)
        return self._model

    def _encode(self, texts: list[str], **options):
        """The texts' vectors (call with the lock held). When the GPU fails,
        the model moves to the CPU and the texts are encoded there."""
        try:
            return self.model.encode(texts, normalize_embeddings=True, **options)
        except RuntimeError as exc:  # CUDA errors are RuntimeErrors
            if self.device != "cuda" or _out_of_memory(exc):
                raise
            print(f"embedding: the GPU failed ({type(exc).__name__}); continuing on the CPU"
                  " until this process is restarted", flush=True)
            self._model = None
            self.device = "cpu"
            return self.model.encode(texts, normalize_embeddings=True, **options)

    def _empty_cache(self) -> None:
        """Release the accelerator's cached buffers (a shared GPU gets its
        memory back between requests)."""
        if self.device not in ("cuda", "mps"):
            return
        import torch

        try:
            (torch.cuda if self.device == "cuda" else torch.mps).empty_cache()
        except RuntimeError:  # a lost GPU has nothing to release
            pass

    @property
    def revision(self) -> str:  # noqa: F811 (replaces the base's empty value)
        """The model's revision (commit) in the local Hugging Face cache, or
        "" when it cannot be found. Read without loading the model."""
        if self._revision is None:
            try:
                from pathlib import Path

                from huggingface_hub import snapshot_download

                path = snapshot_download(self.model_name, local_files_only=True)
                self._revision = Path(path).name
            except Exception:  # noqa: BLE001 — not cached, or no hub library
                self._revision = ""
        return self._revision

    @property
    def loaded(self) -> bool:
        return self._model is not None

    def unload(self) -> None:
        """Free the model's memory; the next encode reloads it."""
        import gc

        with self._lock:
            if self._model is None:
                return
            self._model = None
            gc.collect()
            self._empty_cache()

    def _encode_fitting(self, texts: list[str]) -> list:
        """The texts' vectors, as one batch when the GPU's memory allows,
        else in halves (a batch is padded to its longest text, so a few
        very long texts can need more memory than there is)."""
        try:
            return list(self._encode(texts, batch_size=len(texts), show_progress_bar=False))
        except RuntimeError as exc:
            if not _out_of_memory(exc) or len(texts) == 1:
                raise
        self._empty_cache()
        half = len(texts) // 2
        return self._encode_fitting(texts[:half]) + self._encode_fitting(texts[half:])

    def embed(self, texts: list[str], batch_size: int = 32) -> list[list[float]]:
        self.last_used = time.monotonic()
        out: list = [None] * len(texts)
        # Texts of similar length are encoded together, longest first: a
        # batch is padded to its longest text, so mixed lengths waste most
        # of the work.
        order = sorted(range(len(texts)), key=lambda i: len(texts[i]), reverse=True)
        for start in range(0, len(order), batch_size):
            batch = order[start : start + batch_size]
            with self._lock:
                vectors = self._encode_fitting([texts[i] for i in batch])
            for i, vector in zip(batch, vectors, strict=True):
                out[i] = vector.tolist()
        # Release the GPU allocator's cached buffers after each document —
        # without this a full-library sync accumulates tens of GB of cache.
        with self._lock:
            self._empty_cache()
        return out

    def embed_query(self, text: str, kind: str = "passages") -> list[float]:
        prompt = {"passages": _QUERY_PROMPT, "items": _ITEM_QUERY_PROMPT}[kind]
        self.last_used = time.monotonic()
        with self._lock:
            vector = self._encode([prompt + text])[0]
        return vector.tolist()


def _out_of_memory(exc: BaseException) -> bool:
    """Whether the error is the GPU running out of memory (as opposed to
    the GPU being gone)."""
    return type(exc).__name__ == "OutOfMemoryError"


# How many batches of texts are read from the database and embedded in one
# go, so that texts of similar length can be encoded together.
BATCHES_AT_ONCE = 32


ABSTRACT_WORDS = 500  # how much of an abstract is embedded


def item_document(title: str, abstract: str | None) -> str:
    """The text embedded for an item: its title and the first
    ABSTRACT_WORDS words of its abstract. A real abstract is shorter; a
    longer one holds the paper's body text or several texts in one field,
    which would blur the vector. The stored abstract is not cut."""
    parts = [title, " ".join((abstract or "").split()[:ABSTRACT_WORDS])]
    return "\n".join(p for p in parts if p)


def vector_literal(vector: list[float]) -> str:
    """A vector as PostgreSQL reads it."""
    return "[" + ",".join(repr(float(x)) for x in vector) + "]"


def check_revision(conn: psycopg.Connection, embedder: Embedder) -> None:
    """Refuse an embedder whose model revision differs from the one that
    made the stored vectors (vectors of two revisions are not comparable).
    The first vectors written record the revision. An embedder without a
    revision (the fake one) is not checked."""
    if not embedder.revision:
        return
    row = conn.execute("SELECT value FROM meta WHERE name = 'embedding_revision'").fetchone()
    if row is None:
        conn.execute("INSERT INTO meta (name, value) VALUES ('embedding_revision', %s)",
                     (embedder.revision,))
    elif row["value"] != embedder.revision:
        raise RuntimeError(
            f"the collection was embedded with model revision {row['value']}, but this"
            f" embedder has revision {embedder.revision}; vectors of different revisions"
            " cannot be compared")


def _portion(batch_size: int, limit: int | None, done: int) -> int:
    """How many texts to read next: BATCHES_AT_ONCE batches, or what is
    left of the limit."""
    portion = batch_size * BATCHES_AT_ONCE
    return portion if limit is None else min(portion, limit - done)


def embed_pending_items(conn: psycopg.Connection, embedder: Embedder,
                        batch_size: int = 32, limit: int | None = None) -> int:
    """Give every item without a vector one, a portion at a time, each
    portion committed; returns how many were embedded. With `limit`, stops
    once that many are done, leaving the rest for a later call."""
    check_revision(conn, embedder)
    done = 0
    while limit is None or done < limit:
        rows = conn.execute("SELECT key, title, abstract FROM items WHERE embedding IS NULL"
                            " ORDER BY key LIMIT %s", (_portion(batch_size, limit, done),)).fetchall()
        if not rows:
            conn.commit()
            return done
        vectors = embedder.embed([item_document(r["title"], r["abstract"]) for r in rows],
                                 batch_size)
        conn.cursor().executemany(
            "UPDATE items SET embedding = %s WHERE key = %s",
            [(vector_literal(v), r["key"]) for r, v in zip(rows, vectors, strict=True)])
        conn.commit()
        done += len(rows)
    return done


def embed_pending_passages(conn: psycopg.Connection, embedder: Embedder,
                           batch_size: int = 32, limit: int | None = None) -> int:
    """Give every passage without a vector one, except artefacts, which
    never get one; returns how many were embedded. `limit` as for items."""
    check_revision(conn, embedder)
    done = 0
    while limit is None or done < limit:
        rows = conn.execute(
            "SELECT item, idx, coalesce(embed_text, text) AS text FROM passages"
            " WHERE embedding IS NULL AND NOT artefact ORDER BY item, idx LIMIT %s",
            (_portion(batch_size, limit, done),)).fetchall()
        if not rows:
            conn.commit()
            return done
        vectors = embedder.embed([r["text"] for r in rows], batch_size)
        conn.cursor().executemany(
            "UPDATE passages SET embedding = %s WHERE item = %s AND idx = %s",
            [(vector_literal(v), r["item"], r["idx"]) for r, v in zip(rows, vectors, strict=True)])
        conn.commit()
        done += len(rows)
    return done


def pending(conn: psycopg.Connection) -> dict:
    """Whether any item ("items") or passage ("passages") waits for a vector."""
    waiting = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM items WHERE embedding IS NULL) AS items,"
        " EXISTS (SELECT 1 FROM passages WHERE embedding IS NULL AND NOT artefact) AS passages"
    ).fetchone()
    conn.commit()
    return waiting


def embed_pending(conn: psycopg.Connection, embedder: Embedder,
                  batch_size: int = 32, limit: int | None = None) -> tuple[int, int]:
    """Give every item and passage still without a vector its vector:
    items admitted by a lookup, a PDF upload or a surveillance run, a preprint
    replaced by its published version, shortened passages. Returns (items,
    passages) embedded. With `limit`, about that many texts are embedded
    and the rest wait for a later call. When nothing waits, the model is
    not touched."""
    waiting = pending(conn)
    items = embed_pending_items(conn, embedder, batch_size, limit) if waiting["items"] else 0
    if limit is not None:
        limit = max(limit - items, 0)
    passages = (embed_pending_passages(conn, embedder, batch_size, limit)
                if waiting["passages"] and limit != 0 else 0)
    return items, passages


def download_model(revision: str | None = None, model_name: str = MODEL) -> str:
    """Fetch the model into the local cache (the given revision, else the
    newest) and return the revision fetched. Needs the network."""
    from huggingface_hub import snapshot_download

    path = snapshot_download(model_name, revision=revision or None)
    return path.rstrip("/").rsplit("/", 1)[1]


def stored_revision(conn: psycopg.Connection) -> str:
    """The model revision that made the collection's vectors; "" when none is recorded."""
    row = conn.execute("SELECT value FROM meta WHERE name = 'embedding_revision'").fetchone()
    return row["value"] if row else ""
