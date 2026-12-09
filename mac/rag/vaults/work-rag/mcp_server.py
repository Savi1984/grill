#!/usr/bin/env python3
"""local-rag-work MCP server: ../../server.py with this folder's vault.json (the Work-RAG vault)."""
import os
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
os.environ["RAG_VAULT_CONFIG"] = str(HERE / "vault.json")
sys.path.insert(0, str(HERE.parents[1]))
import server  # noqa: E402  (Scripts/server.py)

server.mcp.run()
