#!/usr/bin/env python3
"""Live checks of the sudoc-sru server against the real Abes services.

The offline tests (tests/) replay hand-built responses; this script checks the
assumptions they encode against www.sudoc.abes.fr and www.sudoc.fr: UNIMARC
zones (029 NNT, 214, 328, $4 role codes), sort keys, diagnostics, encoding.

  # depuis la racine du dépôt (Windows : mcp\\sudoc-sru\\scripts\\live_check.py)
  uv run --with "fastmcp>=3.4,<4" --with httpx python mcp/sudoc-sru/scripts/live_check.py
"""
from __future__ import annotations

import importlib.util
import pathlib
import sys
import traceback

# Consoles Windows (cp1252) : les accents et tirets du rapport passeraient mal.
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.argv = [sys.argv[0], "--transport", "stdio"]
spec = importlib.util.spec_from_file_location(
    "sudoc_srv", pathlib.Path(__file__).resolve().parent.parent / "mcp_server.py")
srv = importlib.util.module_from_spec(spec)
spec.loader.exec_module(srv)

failures = 0


def check(name: str, fn) -> None:
    global failures
    try:
        detail = fn()
        print(f"PASS  {name}" + (f" — {detail}" if detail else ""))
    except Exception as e:  # noqa: BLE001 — report every check
        failures += 1
        print(f"FAIL  {name} — {type(e).__name__}: {e}")
        traceback.print_exc(limit=1, file=sys.stdout)


def ok(out: dict) -> dict:
    assert out["error"] is None, out["error"]
    return out


def count_spaces():
    a = ok(srv.count_records("mti=jardins japonais"))["total_found"]
    b = ok(srv.count_records("mti=jardins and mti=japonais"))["total_found"]
    assert a > 0 and a == b, (a, b)
    return f"{a} notices"


def sort_by(order: str):
    def run():
        recs = ok(srv.search_sudoc("msu=bibliotheques numeriques", max_results=20,
                                   sort=order))["results"]
        years = [r["year"] for r in recs if r.get("year")]
        expected = sorted(years, reverse=order == "date_desc")
        assert years == expected, years
        return f"{years[:5]}…"
    return run


def thesis_record():
    out = ok(srv.search_sudoc("msu=apprentissage automatique", doc_type="these",
                              year_from=2018, max_results=20))
    recs = out["results"]
    assert recs and all(r["doc_type"] == "thèse" for r in recs)
    with_nnt = [r for r in recs if r.get("nnt")]
    with_disc = [r for r in recs if (r.get("thesis") or {}).get("discipline")]
    with_dir = [r for r in recs if any(c.get("role") == "directeur de thèse"
                                       for c in r.get("contributors", []))]
    assert with_nnt and with_disc and with_dir, (len(with_nnt), len(with_disc), len(with_dir))
    r = with_dir[0]
    return (f"{len(with_nnt)}/{len(recs)} NNT, {len(with_disc)} disciplines, "
            f"{len(with_dir)} directeurs — ex. {r.get('nnt')} {r.get('thesis')}")


def recent_publisher():
    recs = ok(srv.search_sudoc("msu=sociologie", doc_type="livre", year_from=2023,
                               max_results=20))["results"]
    with_pub = [r for r in recs if r.get("publisher")]
    assert len(with_pub) >= len(recs) * 0.8, f"{len(with_pub)}/{len(recs)}"
    return f"{len(with_pub)}/{len(recs)} avec éditeur"


def diagnostic():
    out = srv.search_sudoc("mti=(jardins")
    assert out["error"] and "diagnostic" in out["error"], out
    return out["error"][:90]


def ppn_lookup():
    out = ok(srv.lookup_by_ppn("070685045"))
    return out["results"][0].get("title")


def isbn_lookup():
    out = ok(srv.lookup_by_isbn("2-08-160375-6"))   # guide, série A1
    return f"{out['returned']} notice(s)"


def holdings():
    out = ok(srv.get_holdings("070685045"))
    return f"{out['results'][0]['libraries_count']} bibliothèques"


def scan():
    out = ok(srv.scan_index("per", "eco,u", maximum_terms=5))
    assert out["results"] and out["results"][0].get("term"), out
    return out["results"][0]


def grouping():
    out = ok(srv.search_sudoc("mti=gargantua and aut=rabelais", max_results=30,
                              group_editions=True))
    grouped = [r for r in out["results"] if r.get("other_editions")]
    return f"{out['returned']} œuvres pour {30 if out['total_found'] >= 30 else out['total_found']} notices, {len(grouped)} regroupements"


for name, fn in [
    ("espaces encodées %20 = AND", count_spaces),
    ("tri date_desc", sort_by("date_desc")),
    ("tri date_asc", sort_by("date_asc")),
    ("notice de thèse (029, 328, $4 727)", thesis_record),
    ("éditeur des notices récentes (214)", recent_publisher),
    ("diagnostic SRU sur requête invalide", diagnostic),
    ("lookup_by_ppn", ppn_lookup),
    ("lookup_by_isbn", isbn_lookup),
    ("get_holdings (multiwhere)", holdings),
    ("scan_index per", scan),
    ("group_editions", grouping),
]:
    check(name, fn)

sys.exit(1 if failures else 0)
