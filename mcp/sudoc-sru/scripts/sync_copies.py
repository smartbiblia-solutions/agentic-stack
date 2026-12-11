#!/usr/bin/env python3
"""Regenerate modal/mcp_server_stateless.py from ../mcp_server.py.

Nothing is mounted into the Modal image, so the server's code lives inside
make_mcp_server(). Its body is rewritten here — argparse layer replaced by its
defaults — and the Modal wrapper (`web`, `test_tool`) is left untouched.

Run it after every change to mcp_server.py, and commit both files together.

  python3 mcp/sudoc-sru/scripts/sync_copies.py
"""
import pathlib
import re
import textwrap

root = pathlib.Path(__file__).resolve().parent.parent
src = (root / "mcp_server.py").read_text()

body = src[src.index("# ══════════════════════════════════════════════════════════════════════════════\n"
                     "# SECTION : CLI args"):src.index('\nif __name__ == "__main__":')]
consts = '''HTTP_TIMEOUT   = 30.0
MAX_RETRIES    = 3
BACKOFF_BASE   = 1.0
BACKOFF_FACTOR = 2.0
JITTER_MAX     = 0.25
TRACE_DEFAULT  = False

'''
body = consts + body[body.index('SRU_BASE_URL = '):]
imports = '''import random
import re
import time
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
from typing import Any

import httpx
from fastmcp import FastMCP

'''

path = root / "modal/mcp_server_stateless.py"
modal = path.read_text()
inner = textwrap.indent(imports + body.rstrip() + "\n\nreturn mcp\n", "    ")
inner = re.sub(r"^\s+$", "", inner, flags=re.M)
start = modal.index("    import ", modal.index("def make_mcp_server():"))
end = modal.index("\n\n@app.function(secrets=SECRETS)\n@modal.concurrent")
path.write_text(modal[:start] + inner.rstrip() + "\n" + modal[end:])
