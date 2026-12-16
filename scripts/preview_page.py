"""Preview the web page on this machine, with made-up contents.

For work on the page's design: it serves server/src/scriptorium_server/web/
as the server does and answers the page's requests with sample items, so
no database, login or model is needed. The page is read anew at every
request: edit it, reload the browser.

Run:  python3 scripts/preview_page.py     then open http://127.0.0.1:8770
"""

import json
import re
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

WEB = Path(__file__).resolve().parent.parent / "server/src/scriptorium_server/web"
TOPICS = ["news recommender systems", "political polarization", "online incivility",
          "generative agents", "selective exposure", "misinformation", "platform governance",
          "computational text analysis", "opinion dynamics", "journalism and automation"]
FRAMES = ["A longitudinal study of {}", "{}: evidence from a field experiment",
          "Rethinking {} in hybrid media systems", "Measuring {} with language models",
          "How {} shapes public debate: a systematic review of two decades of research"]
VENUES = [("Journal of Sample Studies", "journalArticle"), ("Sample Communication Review", "journalArticle"),
          ("Proceedings of the Sample Conference", "conferencePaper"), ("Sample Preprints", "preprint")]
ITEMS = []
for n in range(60):
    venue, kind = VENUES[n % len(VENUES)]
    topic = TOPICS[n % len(TOPICS)]
    ITEMS.append({
        "key": f"SAMPLE{n:02d}", "citation_key": f"sample{2026 - n % 6}{n:02d}", "type": kind,
        "title": FRAMES[n % len(FRAMES)].format(topic).capitalize(),
        "authors": [f"{'ABCDEFG'[a]}. Sample-{n + a}" for a in range(1 + n % 5)],
        "year": 2026 - n % 6, "date": f"{2026 - n % 6}-0{1 + n % 9}-15", "venue": venue,
        "publisher": "Sample Press", "doi": f"10.1000/sample.{n}", "arxiv_id": None,
        "has_extractions": n % 3 == 0, "reproduction_held": False,
        "abstract": (f"This sample abstract stands in for a real one. It concerns {topic} and is"
                     " long enough to show how a paragraph of text sits in the page. ") * 3})
COLLECTIONS = [
    {"collection": 3, "kind": "active", "name": "simulation chapter", "created": "2026-11-20T10:00:00",
     "updated": "2026-12-11T10:00:00", "item_count": 2, "keys": [i["key"] for i in ITEMS[30:32]]},
    {"collection": 4, "kind": "active", "name": "methods to read before the grant deadline", "created": "2026-11-02T10:00:00",
     "updated": "2026-11-28T10:00:00", "item_count": 23, "keys": [i["key"] for i in ITEMS[35:58]]},
    {"collection": 1, "kind": "active", "name": "reading list", "created": "2026-12-01T10:00:00",
     "updated": "2026-12-10T10:00:00", "item_count": 7, "keys": [i["key"] for i in ITEMS[:7]]},
    {"collection": 2, "kind": "history", "name": "news diversity 2026", "workflow": "search",
     "request": {"query": "news recommender systems and the diversity of news people consume"},
     "created": "2026-12-12T09:30:00", "updated": "2026-12-12T09:30:00",
     "item_count": 12, "keys": [i["key"] for i in ITEMS[10:22]]}]
HISTORY = [
    {"entry": 9, "at": "2026-12-13T15:42:10+01:00", "kind": "search in full text", "route": "mcp", "agent": "claude-code",
     "asked": "how is the diversity of consumed news measured", "filters": {"item_keys": ["SAMPLE00"]}, "results": 6},
    {"entry": 8, "at": "2026-12-13T15:40:02+01:00", "kind": "search by meaning", "route": "mcp", "agent": "claude-code",
     "asked": "news recommender systems and the diversity of news people consume",
     "filters": {"years": [2026], "types": ["journalArticle", "conferencePaper"], "has_extractions": True}, "results": 10},
    {"entry": 7, "at": "2026-12-13T11:05:44+01:00", "kind": "list", "route": "web", "agent": "web",
     "asked": "polarization", "filters": {"year_from": 2024}, "results": 25},
    {"entry": 6, "at": "2026-12-12T16:20:31+01:00", "kind": "lookup", "route": "mcp", "agent": "claude-code",
     "asked": "10.1000/sample.4, arxiv:2603.13270", "filters": {}, "results": 2},
    {"entry": 5, "at": "2026-12-12T09:12:09+01:00", "kind": "list", "route": "mcp", "agent": "claude-code",
     "asked": "", "filters": {"authors": ["A. Sample-3"], "year_from": 2022, "year_to": 2026}, "results": 14},
    {"entry": 4, "at": "2026-12-10T14:01:50+01:00", "kind": "search by meaning", "route": "web", "agent": "web",
     "asked": "generative agents in social simulation", "filters": {"types": ["preprint"]}, "results": 25},
]
UPLOADS: list[dict] = []   # sample uploads; each is "read" after two looks
NOTICE = "Sample notice text.\n\nThe real server shows its notice here."


def chosen(filters: dict) -> list[dict]:
    """The sample items the filters leave: a rough stand-in for the server's rules."""
    items = ITEMS
    if words := str(filters.get("text") or "").lower().replace('"', "").split():
        items = [i for i in items if all(w.lstrip("-") in (i["title"] + i["venue"]).lower() for w in words)]
    if filters.get("types"):
        items = [i for i in items if i["type"] in filters["types"]]
    if filters.get("venues"):
        items = [i for i in items if i["venue"].lower() in [v.lower() for v in filters["venues"]]]
    if filters.get("authors"):
        surnames = [a.split()[-1].lower() for a in filters["authors"]]
        items = [i for i in items if any(s in " ".join(i["authors"]).lower() for s in surnames)]
    if filters.get("year_from"):
        items = [i for i in items if i["year"] >= filters["year_from"]]
    if filters.get("year_to"):
        items = [i for i in items if i["year"] <= filters["year_to"]]
    if filters.get("has_extractions"):
        items = [i for i in items if i["has_extractions"]]
    if filters.get("collections"):
        keys = {k for c in COLLECTIONS if str(c["collection"]) in map(str, filters["collections"])
                for k in c["keys"]}
        items = [i for i in items if i["key"] in keys]
    return items


def shown(collection: dict) -> dict:
    return {k: v for k, v in collection.items() if k != "keys"}


def answer(path: str, body: dict) -> dict | None:
    filters = body.get("filters") or {}
    if path == "/auth/me":
        return {"name": "3f2a9c1e-sample-identifier", "admin": False}
    if path == "/auth/logout":
        return {}
    if path == "/v1/contents":
        by_type = {t: sum(i["type"] == t for i in ITEMS) * 20831 for _, t in VENUES}
        return {"items": sum(by_type.values()), "by_type": by_type, "added_last_week": 9874}
    if path == "/v1/notice":
        return {"accepted": True, "notice": "sample", "text": NOTICE}
    if path == "/v1/items":
        items = sorted(chosen(filters), key=lambda i: -i["year"])
        offset, count = body.get("offset", 0), body.get("count", 20)
        return {"total": len(items), "items": items[offset:offset + count]}
    if path == "/v1/search/items":
        words = set(re.findall(r"\w+", body.get("query", "").lower()))
        ranked = sorted(chosen(filters), key=lambda i: -len(words & set(i["title"].lower().split())))
        return {"items": [{**i, "score": round(0.82 - 0.011 * n, 4)}
                          for n, i in enumerate(ranked[:body.get("count", 20)])]}
    if path.startswith("/v1/items/"):
        key = path.rsplit("/", 1)[1]
        found = next((i for i in ITEMS if i["key"] == key), None)
        return found and {**found, "collections": [shown(c) for c in COLLECTIONS if key in c["keys"]]}
    if path == "/v1/facets":
        field = {"venue": "venue", "type": "type"}.get(body.get("field"), "venue")
        without = {k: v for k, v in filters.items() if k not in ("venues", "types")}
        counts: dict = {}
        for i in chosen(without):
            if body.get("contains", "").lower() in str(i[field]).lower():
                counts[i[field]] = counts.get(i[field], 0) + 1
        return {"field": field, "more": False,
                "values": [{"value": v, "items": n} for v, n in sorted(counts.items(), key=lambda c: -c[1])]}
    if path == "/v1/authors":
        typed = str(body.get("text", "")).lower().split()[-1:]
        counts: dict = {}
        for i in ITEMS:
            for name in i["authors"]:
                if typed and typed[0] in name.lower():
                    counts[name] = counts.get(name, 0) + 1
        best = sorted(counts.items(), key=lambda c: -c[1])[:body.get("count", 8)]
        return {"authors": [{"name": name, "items": n} for name, n in best]}
    if path == "/v1/bibtex":
        return {"bibtex": "".join(f"@article{{{k},\n  title = {{A sample entry}}\n}}\n" for k in body.get("keys", []))}
    if path == "/v1/collections/list":
        return {"total": len(COLLECTIONS), "collections": [shown(c) for c in COLLECTIONS]}
    if path == "/v1/collections/add":
        name = str(body.get("collection", "")).strip()
        found = next((c for c in COLLECTIONS if c["name"] == name or str(c["collection"]) == name), None)
        if found is None:
            found = {"collection": len(COLLECTIONS) + 1, "kind": "active", "name": name,
                     "created": "2026-12-13T12:00:00", "updated": "2026-12-13T12:00:00",
                     "item_count": 0, "keys": []}
            COLLECTIONS.append(found)
        found["keys"] += [k for k in body.get("keys", []) if k not in found["keys"]]
        found["item_count"] = len(found["keys"])
        return shown(found)
    if path == "/v1/history":
        found = [e for e in HISTORY if body.get("contains", "").lower() in json.dumps(e).lower()]
        offset = body.get("offset", 0)
        return {"total": len(found), "entries": found[offset:offset + body.get("count", 50)]}
    if path == "/v1/history/export":
        return {"link": "/export/history/sample", "minutes": 15}
    if path == "/v1/history/clear":
        deleted = len(HISTORY)
        HISTORY.clear()
        return {"deleted": deleted}
    if path == "/v1/history/show":
        found = next(e for e in HISTORY if e["entry"] == body.get("entry"))
        keys = [i["key"] for i in ITEMS[found["entry"] % 7:][:found["results"]]]
        by_key = {i["key"]: i for i in ITEMS}
        return {**found, "keys": keys,
                "items": [{**by_key[k], "rank": n} for n, k in enumerate(keys[:body.get("count", 50)], 1)]}
    if path == "/v1/reproductions":
        n = len(UPLOADS)
        UPLOADS.append({"upload": n + 1, "looks": 0, "item": ITEMS[(7 * n + 1) % len(ITEMS)]["key"], "bad": n % 4 == 3})
        return {"upload": n + 1, "status": "waiting"}
    if path == "/v1/pdf_uploads":
        out = []
        for u in UPLOADS:
            u["looks"] += 1
            state = "processing" if u["looks"] < 3 else "rejected" if u["bad"] else "stored"
            out.append({"upload": u["upload"], "state": state, "item": None if u["bad"] else u["item"],
                        "result": "the PDF is not the publication it names" if state == "rejected" else None})
        return {"total": len(out), "uploads": out[::-1]}
    if path == "/v1/bibtex/import":
        count = len(re.findall(r"^\s*@(?!string|preamble|comment)", body.get("text", ""), re.M | re.I))
        keys = [i["key"] for i in ITEMS[:max(0, count - 2)]]
        filed = answer("/v1/collections/add", {"collection": body.get("collection"), "keys": keys})
        return {"entries": count, "found": keys, "added": min(3, len(keys)),
                "not_found": [{"entry": "sample2019", "identifier": "doi:10.1000/none", "why": "not known to the registry"}][:max(0, count - len(keys) - 1)],
                "without_identifier": [{"entry": "book2001", "title": "A sample book without a DOI"}][:1 if count > len(keys) else 0],
                "collection": filed}
    if path == "/v1/collections/show":
        found = next(c for c in COLLECTIONS if str(c["collection"]) == str(body.get("collection")))
        by_key = {i["key"]: i for i in ITEMS}
        return {**shown(found), "items": [by_key[k] for k in found["keys"][body.get("offset", 0):][:body.get("count", 50)]]}
    if path == "/v1/collections/edit":
        found = next(c for c in COLLECTIONS if str(c["collection"]) == str(body.get("collection")))
        if body.get("delete"):
            COLLECTIONS.remove(found)
            return {"deleted": found["collection"]}
        found["name"] = body.get("name") or found["name"]
        if body.get("keep"):
            found["kind"] = "active"
        return shown(found)
    if path == "/v1/collections/remove":
        found = next(c for c in COLLECTIONS if str(c["collection"]) == str(body.get("collection")))
        found["keys"] = [k for k in found["keys"] if k not in body.get("keys", [])]
        found["item_count"] = len(found["keys"])
        return shown(found)
    if path == "/v1/export/link":
        return {"link": "/export/sample", "minutes": 15, "format": body.get("format", "biblatex")}
    return None


class Preview(BaseHTTPRequestHandler):
    def send(self, status: int, kind: str, data: bytes, **headers: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(data)

    def reply(self, body: dict) -> None:
        path = self.path.split("?")[0]
        if path == "/":
            return self.send(200, "text/html; charset=utf-8", (WEB / "index.html").read_bytes())
        if path == "/initial.svg":
            return self.send(200, "image/svg+xml", (WEB / "initial.svg").read_bytes())
        if path == "/auth/login":
            return self.send(303, "text/plain", b"", Location="/")
        if path == "/export/history/sample":
            text = json.dumps({"exported": "2026-12-16T15:00:00+01:00", "entries": [
                {**e, "inputs": {"query": e.get("asked", "")}, "returned": {}} for e in HISTORY]}, indent=1)
            return self.send(200, "application/json", text.encode(),
                             Content_Disposition='attachment; filename="scriptorium-history-sample.json"')
        if path == "/export/sample":
            return self.send(200, "text/plain", b"A sample file.\n",
                             Content_Disposition='attachment; filename="sample.bib"')
        found = answer(path, body)
        if found is None:
            return self.send(404, "application/json", b'{"error": "the preview has no answer for this request"}')
        self.send(200, "application/json", json.dumps(found).encode())

    def do_GET(self) -> None:
        self.reply({})

    def do_POST(self) -> None:
        length = int(self.headers.get("Content-Length") or 0)
        sent = self.rfile.read(length)
        is_json = "json" in (self.headers.get("Content-Type") or "")
        self.reply(json.loads(sent or b"{}") if is_json else {})

    def log_message(self, *args) -> None:
        pass


if __name__ == "__main__":
    print("The page's preview is at http://127.0.0.1:8770 (sample contents). Ctrl-C to stop.")
    HTTPServer(("127.0.0.1", 8770), Preview).serve_forever()
