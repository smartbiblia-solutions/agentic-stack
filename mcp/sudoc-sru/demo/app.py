#!/usr/bin/env python3
"""
Standalone Gradio demo of the sudoc-sru MCP server, deployable as a Hugging Face Space.

The six tools are the canonical `mcp_server.py` ones — same names, same
arguments, same envelope — through `sudoc_core.py`, which is generated from the
server by `../scripts/sync_copies.py` (the Space is pushed from this folder
alone, so it cannot import the server). This file only adds the Gradio layer.
Two deliberate narrowings: `max_results` is clamped to 10, and PPN lists are a
plain `str` (comma-separated) rather than `str | list[str]`, which Gradio's MCP
schema renders poorly.

Local run:
    uv run --with 'gradio[mcp]>=6,<7' --with httpx app.py

Environment:
    GRADIO_SERVER_NAME   bind address (default 0.0.0.0)
    GRADIO_SERVER_PORT   port (default 7860)
    GRADIO_MCP_SERVER    "false" disables the demo MCP endpoint (default true)
"""

from __future__ import annotations

import os
import re
from typing import Any

import gradio as gr

import sudoc_core as core

# Clamped harder than the canonical server: the Abes SRU service is a shared
# public endpoint and every visitor's click is attributed to this Space's host.
MAX_RESULTS = 10
MAX_PPNS = 10


def _doc(fn: Any, note: str | None = None) -> str:
    """The canonical tool's docstring, with the demo's narrowing before Args."""
    doc = fn.__doc__ or ""
    if note:
        # Indented or not: Python 3.13 strips docstring indentation at compile time.
        doc = re.sub(r"\n([ \t]*)Args:", lambda m: f"\n{m[1]}{note}\n\n{m[1]}Args:", doc, count=1)
    return doc


def _opt(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip() or None
    return value


def _year(value: Any) -> int | None:
    if value in (None, ""):
        return None
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _too_many(command: str, n: int) -> dict:
    return {"source": "sudoc-sru", "command": command, "total_found": None, "returned": 0,
            "results": [], "error": f"{n} PPN : {MAX_PPNS} au plus par appel sur cette démo."}


def _ppn_list(value: str) -> list[str]:
    return [p for p in re.split(r"[\s,;]+", value or "") if p]


# ── MCP tools (the only functions exposed with gr.api) ────────────────────────

def search_sudoc(
    query: str,
    max_results: int = 10,
    start: int = 1,
    doc_type: str | None = None,
    language: str | None = None,
    country: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    sort: str | None = None,
    group_editions: bool = False,
) -> dict:
    return core.search_sudoc(
        query=query or "", max_results=max(1, min(int(max_results or 10), MAX_RESULTS)),
        start=max(1, int(start or 1)), doc_type=_opt(doc_type), language=_opt(language),
        country=_opt(country), year_from=_year(year_from), year_to=_year(year_to),
        sort=_opt(sort), group_editions=bool(group_editions),
    )


def lookup_by_ppn(ppn: str) -> dict:
    ppns = _ppn_list(ppn)
    if len(ppns) > MAX_PPNS:
        return _too_many("lookup_by_ppn", len(ppns))
    return core.lookup_by_ppn(ppns or "")


def lookup_by_isbn(isbn: str) -> dict:
    return core.lookup_by_isbn(isbn or "")


def count_records(
    query: str,
    doc_type: str | None = None,
    language: str | None = None,
    country: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
) -> dict:
    return core.count_records(query or "", _opt(doc_type), _opt(language), _opt(country),
                              _year(year_from), _year(year_to))


def get_holdings(ppn: str) -> dict:
    ppns = _ppn_list(ppn)
    if len(ppns) > MAX_PPNS:
        return _too_many("get_holdings", len(ppns))
    return core.get_holdings(ppns or "")


def scan_index(index_key: str, term: str, maximum_terms: int = 25,
               response_position: int = 1) -> dict:
    return core.scan_index(index_key or "", term or "", int(maximum_terms or 25),
                           int(response_position or 1))


_NARROW = (f"On this demo endpoint, `max_results` is capped at {MAX_RESULTS}, "
           "whatever the range stated below.")
_PPNS = (f"On this demo endpoint, `ppn` is a string — one PPN or several separated by "
         f"commas — and at most {MAX_PPNS} PPNs are accepted.")
search_sudoc.__doc__ = _doc(core.search_sudoc, _NARROW)
lookup_by_ppn.__doc__ = _doc(core.lookup_by_ppn, _PPNS)
lookup_by_isbn.__doc__ = _doc(core.lookup_by_isbn)
count_records.__doc__ = _doc(core.count_records)
get_holdings.__doc__ = _doc(core.get_holdings, _PPNS)
scan_index.__doc__ = _doc(core.scan_index)


# ── Presentation ──────────────────────────────────────────────────────────────

# Gradio negotiates the iframe height with the parent page and stops honouring
# growth after a few increases, so on a Space a long Markdown block ends up
# unreachable. Bound what the Markdown shows; the raw JSON beside it carries
# everything the tool returned.
MAX_ABSTRACT_CHARS = 800
MAX_LIBRARIES = 15


def _esc(text: Any) -> str:
    return str(text if text not in (None, "") else "—").replace("|", "\\|").replace("\n", " ")


def _excerpt(text: str, limit: int = MAX_ABSTRACT_CHARS) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[:limit].rstrip() + " […]"


def _link(label: str, url: str | None) -> str:
    return f"[{_esc(label)}]({url})" if url else _esc(label)


def _names(people: list[dict] | None, with_role: bool = False) -> str:
    out = []
    for p in people or []:
        name = p.get("name") or "—"
        if with_role and p.get("role"):
            name += f" ({p['role']})"
        out.append(name)
    return ", ".join(out)


def _notes(payload: dict) -> list[str]:
    lines = [f"_{n}_" for n in payload.get("notes") or []]
    if payload.get("hint"):
        lines.append(f"_{payload['hint']}_")
    return ["", *lines] if lines else []


def _render_records(payload: dict) -> str:
    total = payload.get("total_found")
    lines = [f"**{payload.get('returned', 0)} sur {total if total is not None else '?'} notices** "
             f"— `{payload.get('query_used', '')}`"]
    if payload.get("next_start"):
        lines[0] += f" — page suivante : `start={payload['next_start']}`"
    lines += _notes(payload)
    results = payload.get("results") or []
    if not results:
        return "\n".join(lines)
    lines += ["", "| Titre | Auteur·rice | Type | Année | Éditeur |", "|---|---|---|---|---|"]
    for r in results:
        title = r.get("title") or "Sans titre"
        if r.get("other_editions"):
            title += f" (+{len(r['other_editions'])} éd.)"
        lines.append(f"| {_link(title, r.get('url'))} | {_esc(_names(r.get('authors')))} "
                     f"| {_esc(r.get('doc_type'))} | {_esc(r.get('year'))} "
                     f"| {_esc(r.get('publisher'))} |")
    first = next((r for r in results if r.get("abstract")), None)
    if first:
        lines += ["", f"**Résumé — {_esc(first.get('title'))}**", "", _excerpt(first["abstract"])]
    return "\n".join(lines)


def _render_detail(payload: dict) -> str:
    blocks = []
    for r in payload.get("results") or []:
        thesis = r.get("thesis") or {}
        lines = [
            f"### {_link(r.get('title') or 'Sans titre', r.get('url'))}",
            "",
            f"- **PPN** : `{r.get('ppn')}` — {r.get('doc_type') or '—'}",
            f"- **Auteur·rice** : {_names(r.get('authors')) or '—'}",
        ]
        if r.get("contributors"):
            lines.append(f"- **Contributions** : {_names(r['contributors'], True)}")
        if r.get("organizations"):
            lines.append(f"- **Collectivités** : {_names(r['organizations'], True)}")
        lines.append(f"- **Publication** : {r.get('publisher') or '—'}, {r.get('place') or '—'}, "
                     f"{r.get('year') or '—'}")
        if thesis:
            lines.append("- **Thèse** : " + " — ".join(
                str(v) for v in (thesis.get("type"), thesis.get("discipline"),
                                 thesis.get("institution"), thesis.get("year"),
                                 thesis.get("note")) if v))
        if r.get("nnt"):
            lines.append(f"- **NNT** : [{r['nnt']}]({r.get('theses_fr_url')})")
        for key, label in (("isbn", "ISBN"), ("doi", "DOI"), ("issn", "ISSN"),
                           ("series", "Collection"), ("language", "Langue"),
                           ("physical_description", "Description")):
            if r.get(key):
                value = r[key]
                lines.append(f"- **{label}** : {', '.join(value) if isinstance(value, list) else value}")
        if r.get("subjects"):
            lines.append(f"- **Sujets** : {' ; '.join(r['subjects'])}")
        if r.get("keywords"):
            lines.append(f"- **Mots-clés** : {', '.join(r['keywords'])}")
        if r.get("classification"):
            lines.append(f"- **Classification** : {', '.join(r['classification'])}")
        for url in r.get("urls") or []:
            lines.append(f"- **En ligne** : {url}")
        if r.get("abstract"):
            lines += ["", "**Résumé**", "", _excerpt(r["abstract"])]
        blocks.append("\n".join(lines))
    if payload.get("not_found"):
        blocks.append(f"_Introuvables : {', '.join(payload['not_found'])}_")
    return "\n\n---\n\n".join(blocks) or "_Aucune notice._"


def _render_count(payload: dict) -> str:
    return "\n".join([f"**{payload.get('total_found', 0)} notices** — `{payload.get('query_used', '')}`",
                      *_notes(payload)])


def _render_holdings(payload: dict) -> str:
    lines = []
    for r in payload.get("results") or []:
        lines += [f"### PPN `{r['ppn']}` — {r.get('libraries_count', 0)} bibliothèque(s)", ""]
        libs = r.get("libraries") or []
        if libs:
            lines += ["| Bibliothèque | RCR |", "|---|---|"]
            lines += [f"| {_esc(lib.get('name'))} | `{lib.get('rcr')}` |" for lib in libs[:MAX_LIBRARIES]]
            if r.get("libraries_count", 0) > MAX_LIBRARIES:
                lines.append(f"| … | +{r['libraries_count'] - MAX_LIBRARIES} |")
        lines.append("")
    lines.append("_Un RCR se réutilise dans la recherche avec l'index `rbc` "
                 "(ex. `rbc=751052105 and msu=...`)._")
    return "\n".join(lines)


def _render_terms(payload: dict) -> str:
    results = payload.get("results") or []
    if not results:
        return "_Aucun terme._"
    lines = [f"Index `{payload.get('index')}` à partir de « {payload.get('start_term')} »", "",
             "| Terme | Notices |", "|---|---|"]
    lines += [f"| {_esc(t.get('term'))} | {t.get('count', '—')} |" for t in results]
    return "\n".join(lines)


def _show(payload: dict, render) -> tuple[str, dict]:
    if payload.get("error"):
        raise gr.Error(payload["error"])
    return render(payload), payload


def _run_search(query, doc_type, language, year_from, year_to, sort, group, max_results, start):
    return _show(search_sudoc(query, int(max_results), int(start or 1), doc_type, language, None,
                              year_from, year_to, sort, group), _render_records)


def _run_lookup(ppn):
    return _show(lookup_by_ppn(ppn), _render_detail)


def _run_isbn(isbn):
    return _show(lookup_by_isbn(isbn), _render_records)


def _run_count(query, doc_type, year_from, year_to):
    return _show(count_records(query, doc_type, None, None, year_from, year_to), _render_count)


def _run_holdings(ppn):
    return _show(get_holdings(ppn), _render_holdings)


def _run_scan(index_key, term, maximum_terms, response_position):
    return _show(scan_index(index_key, term, int(maximum_terms), int(response_position)),
                 _render_terms)


# ── UI ────────────────────────────────────────────────────────────────────────

DOC_TYPES = [("Tous", ""), ("Thèse", "these"), ("Livre imprimé", "livre"),
             ("Livre électronique", "ebook"), ("Périodique", "periodique"),
             ("Article", "article"), ("Manuscrit", "f"), ("Carte", "k"), ("Partition", "m")]
SORTS = [("Ordre du catalogue", ""), ("Pertinence", "relevance"),
         ("Plus récents d'abord", "date_desc"), ("Plus anciens d'abord", "date_asc"),
         ("Titre", "title"), ("Auteur", "author")]

with gr.Blocks(title="Sudoc MCP demo") as demo:
    gr.Markdown(
        "# Sudoc MCP demo\n"
        "Démo autonome du serveur MCP "
        "[`sudoc-sru`](https://github.com/smartbiblia-solutions/agentic-stack/tree/main/mcp/sudoc-sru)"
        " : le catalogue collectif des bibliothèques de l'enseignement supérieur (Abes), "
        "par son service SRU.\n\n"
        "Requêtes en `index=terme`, sans accents de préférence : `mti` (titre), `res` (résumé), "
        "`msu` (sujets), `aut` (auteur), `nth` (note de thèse), `tou` (tous les mots)…"
    )

    with gr.Tab("Recherche"):
        query = gr.Textbox(label="Requête", value="",
                           placeholder="msu=bibliotheques numeriques and mti=usages")
        with gr.Row():
            doc_type = gr.Dropdown(DOC_TYPES, value="", label="Type de document")
            language = gr.Textbox(label="Langue (ISO 639-2)", value="", placeholder="fre")
            year_from = gr.Number(label="Année min.", value=None, precision=0)
            year_to = gr.Number(label="Année max.", value=None, precision=0)
        with gr.Row():
            sort = gr.Dropdown(SORTS, value="", label="Tri")
            group = gr.Checkbox(label="Regrouper les éditions", value=False)
            max_results = gr.Slider(1, MAX_RESULTS, value=5, step=1, label="Résultats")
            start = gr.Number(label="À partir du rang", value=1, precision=0)
        search_btn = gr.Button("Rechercher", variant="primary")
        search_out = gr.Markdown()
        search_raw = gr.JSON(label="Sortie brute de l'outil")
        search_inputs = [query, doc_type, language, year_from, year_to, sort, group,
                         max_results, start]
        gr.Examples(
            examples=[
                ["msu=bibliotheques numeriques", "these", "", 2015, None, "date_desc", False, 5, 1],
                ['res="science ouverte"', "", "fre", None, None, "", False, 5, 1],
                ["mti=gargantua and aut=rabelais", "", "", None, None, "date_asc", True, 10, 1],
                ["nth=sociologie and lyon", "these", "", 2020, 2024, "", False, 5, 1],
                ["intelligence artificielle bibliotheques", "", "", None, None, "relevance", False, 5, 1],
                ['vma="Bibliothèques numériques"', "", "", None, None, "", False, 5, 1],
            ],
            inputs=search_inputs,
            label="Thèses récentes sur un sujet, expression dans les résumés, éditions regroupées, "
                  "note de thèse, requête sans index, index phrase avec accents (zéro résultat et pistes)",
        )
        search_btn.click(_run_search, inputs=search_inputs, outputs=[search_out, search_raw],
                         api_name=False)

    with gr.Tab("Notices par PPN"):
        ppn = gr.Textbox(label="PPN (un ou plusieurs, séparés par des virgules)", value="",
                         placeholder="070685045")
        lookup_btn = gr.Button("Récupérer", variant="primary")
        lookup_out = gr.Markdown()
        lookup_raw = gr.JSON(label="Sortie brute de l'outil")
        gr.Examples(examples=[["070685045"], ["070685045, 190477008"], ["000000000"]],
                    inputs=[ppn], label="Une notice, deux notices, un PPN inconnu")
        lookup_btn.click(_run_lookup, inputs=[ppn], outputs=[lookup_out, lookup_raw], api_name=False)

    with gr.Tab("Notices par ISBN"):
        isbn = gr.Textbox(label="ISBN-10 ou ISBN-13 (tirets facultatifs)", value="",
                          placeholder="2-08-160375-6")
        isbn_btn = gr.Button("Récupérer", variant="primary")
        isbn_out = gr.Markdown()
        isbn_raw = gr.JSON(label="Sortie brute de l'outil")
        gr.Examples(examples=[["2-08-160375-6"], ["978-2-02-023812-0"], ["2707329673"]],
                    inputs=[isbn], label="ISBN-10 du guide Abes, ISBN-13, ISBN-10 sans tirets")
        isbn_btn.click(_run_isbn, inputs=[isbn], outputs=[isbn_out, isbn_raw], api_name=False)

    with gr.Tab("Compter"):
        count_query = gr.Textbox(label="Requête", value="", placeholder="msu=humanites numeriques")
        with gr.Row():
            count_type = gr.Dropdown(DOC_TYPES, value="", label="Type de document")
            count_from = gr.Number(label="Année min.", value=None, precision=0)
            count_to = gr.Number(label="Année max.", value=None, precision=0)
        count_btn = gr.Button("Compter", variant="primary")
        count_out = gr.Markdown()
        count_raw = gr.JSON(label="Sortie brute de l'outil")
        gr.Examples(
            examples=[["msu=humanites numeriques", "", None, None],
                      ["msu=humanites numeriques", "these", None, None],
                      ["msu=humanites numeriques", "", 2020, 2025]],
            inputs=[count_query, count_type, count_from, count_to],
            label="Un corpus, ses thèses, sa période récente",
        )
        count_btn.click(_run_count, inputs=[count_query, count_type, count_from, count_to],
                        outputs=[count_out, count_raw], api_name=False)

    with gr.Tab("Localisations"):
        gr.Markdown("Bibliothèques qui possèdent un document, par PPN (service multiwhere de l'Abes).")
        hold_ppn = gr.Textbox(label="PPN (un ou plusieurs)", value="", placeholder="070685045")
        hold_btn = gr.Button("Localiser", variant="primary")
        hold_out = gr.Markdown()
        hold_raw = gr.JSON(label="Sortie brute de l'outil")
        gr.Examples(examples=[["070685045"], ["070685045, 190477008"]], inputs=[hold_ppn],
                    label="Un document, deux documents")
        hold_btn.click(_run_holdings, inputs=[hold_ppn], outputs=[hold_out, hold_raw], api_name=False)

    with gr.Tab("Explorer un index"):
        gr.Markdown("Formes exactes d'un index phrase (`per`, `org`, `vma`…) et nombre de notices.")
        with gr.Row():
            index_key = gr.Textbox(label="Index", value="per", placeholder="per")
            scan_term = gr.Textbox(label="Début du terme (sans accents)", value="bourdieu")
        with gr.Row():
            maximum_terms = gr.Slider(1, 50, value=15, step=1, label="Termes")
            response_position = gr.Slider(1, 10, value=1, step=1, label="Position du terme")
        scan_btn = gr.Button("Explorer", variant="primary")
        scan_out = gr.Markdown()
        scan_raw = gr.JSON(label="Sortie brute de l'outil")
        gr.Examples(
            examples=[["per", "bourdieu", 15, 1], ["vma", "bibliotheques numeriques", 15, 1],
                      ["org", "universite cote d'azur", 15, 1], ["mti", "paralogue", 15, 5]],
            inputs=[index_key, scan_term, maximum_terms, response_position],
            label="Personne, vedette RAMEAU, collectivité, mots du titre recentrés",
        )
        scan_btn.click(_run_scan, inputs=[index_key, scan_term, maximum_terms, response_position],
                       outputs=[scan_out, scan_raw], api_name=False)

    # The only declared MCP tools. Names match the canonical server's.
    gr.api(search_sudoc, api_name="search_sudoc")
    gr.api(lookup_by_ppn, api_name="lookup_by_ppn")
    gr.api(lookup_by_isbn, api_name="lookup_by_isbn")
    gr.api(count_records, api_name="count_records")
    gr.api(get_holdings, api_name="get_holdings")
    gr.api(scan_index, api_name="scan_index")


if __name__ == "__main__":
    demo.launch(
        theme=gr.themes.Soft(),  # Gradio 6 moved theme from Blocks() to launch()
        server_name=os.getenv("GRADIO_SERVER_NAME", "0.0.0.0"),
        server_port=int(os.getenv("GRADIO_SERVER_PORT", "7860")),
        mcp_server=os.getenv("GRADIO_MCP_SERVER", "true").lower() == "true",
    )
