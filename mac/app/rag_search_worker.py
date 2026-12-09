"""Vault search helper, run by rag_search.py with the vault's own Python (its .venv has chromadb).

argv[1] = the vault's scripts folder (holds common.py with embed() and get_collection(), as used by its
mcp_server.py). Reads one JSON request per line on stdin: {"q": "...", "k": 20}; writes one JSON line back.
Kept running between searches so the embedding model loads only once. Read-only: it only queries the index.
"""
import json
import os
import sys

scripts = sys.argv[1]
sys.path.insert(0, scripts)
os.chdir(scripts)
out = sys.stdout
sys.stdout = sys.stderr  # library chatter must not mix with the JSON replies

try:
    from common import embed, get_collection  # noqa: E402
    collection = get_collection()
    ready = {"ok": True, "count": collection.count()}
except Exception as e:  # report and exit: gRill shows the message
    out.write(json.dumps({"ok": False, "error": f"{type(e).__name__}: {e}"}) + "\n")
    out.flush()
    sys.exit(1)

out.write(json.dumps(ready) + "\n")
out.flush()

for line in sys.stdin:
    try:
        req = json.loads(line)
        q = str(req.get("q") or "").strip()[:2000]
        k = max(1, min(50, int(req.get("k") or 20)))
        res = collection.query(query_embeddings=[embed(q)], n_results=k)
        hits = []
        for doc, meta, dist in zip(res.get("documents", [[]])[0], res.get("metadatas", [[]])[0],
                                   res.get("distances", [[]])[0]):
            meta = meta or {}
            hits.append({"source": meta.get("source") or meta.get("path") or "",
                         "heading": meta.get("heading_path") or "", "score": round(1 - float(dist), 4),
                         "text": doc or ""})
        reply = {"ok": True, "hits": hits}
    except Exception as e:
        reply = {"ok": False, "error": f"{type(e).__name__}: {e}"}
    out.write(json.dumps(reply) + "\n")
    out.flush()
