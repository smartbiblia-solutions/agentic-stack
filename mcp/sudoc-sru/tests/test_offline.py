"""Offline tests of the sudoc-sru server: SRU responses are replayed from fixtures/.

    uv run --with "fastmcp>=3.4,<4" --with httpx --with pytest pytest mcp/sudoc-sru/tests -q
"""
from __future__ import annotations

import importlib.util
import json
import pathlib
import sys
import urllib.parse

import httpx
import pytest

HERE = pathlib.Path(__file__).resolve().parent
FIX = HERE / "fixtures"


@pytest.fixture(scope="module")
def srv():
    argv, sys.argv = sys.argv, ["mcp_server.py", "--transport", "stdio", "--max-retries", "1"]
    try:
        spec = importlib.util.spec_from_file_location("sudoc_srv", HERE.parent / "mcp_server.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
    finally:
        sys.argv = argv
    return mod


def sru(total: int, *records: str, diag: str = "") -> bytes:
    recs = "".join(
        f"<srw:record><srw:recordSchema>unimarc</srw:recordSchema><srw:recordData>"
        f"{(FIX / f'{r}.xml').read_text()}</srw:recordData></srw:record>" for r in records)
    return (
        '<?xml version="1.0" encoding="UTF-8"?><srw:searchRetrieveResponse '
        'xmlns:srw="http://www.loc.gov/zing/srw/" xmlns:diag="http://www.loc.gov/zing/srw/diagnostic/">'
        f"<srw:version>1.1</srw:version><srw:numberOfRecords>{total}</srw:numberOfRecords>"
        f"<srw:records>{recs}</srw:records>{diag}</srw:searchRetrieveResponse>").encode()


@pytest.fixture
def replay(srv, monkeypatch):
    calls: list[str] = []

    def install(body: bytes, status: int = 200):
        def get(url):
            calls.append(url)
            return httpx.Response(status, content=body)
        monkeypatch.setattr(srv.HTTP, "get", get)
        return calls
    return install


def query_of(url: str) -> str:
    return urllib.parse.unquote(url.split("&query=", 1)[1].split("&", 1)[0])


# ── record ────────────────────────────────────────────────────────────────────

def test_thesis_record(srv, replay):
    replay(sru(1, "thesis"))
    r = srv.lookup_by_ppn("12345678x")["results"][0]
    assert r["doc_type"] == "thèse"
    assert r["title"] == "Les bibliothèques numériques : enjeux et usages"
    assert r["thesis"] == {"type": "Thèse de doctorat", "discipline": "Informatique",
                           "institution": "Université Côte d'Azur", "year": "2020"}
    assert r["nnt"] == "2020COAZ4012" and r["theses_fr_url"].endswith("/2020COAZ4012")
    assert r["doi"] == "10.1234/abc"
    assert r["isbn"] == ["978-2-07-036024-5", "2-07-036024-8"]
    assert r["publisher"] == "Université Côte d'Azur" and r["place"] == "Nice"   # 214 ind2=1
    assert r["authors"] == [{"name": "Dupont, Jean", "idref": "123456789"}]
    assert {"name": "Precioso, Frédéric", "idref": "087273934", "role": "directeur de thèse"} in r["contributors"]
    assert {"name": "Martin, Anne", "role": "rapporteur"} in r["contributors"]
    assert r["organizations"][0]["role"] == "établissement de soutenance"
    assert r["organizations"][1]["name"] == "École doctorale STIC. Sophia Antipolis"
    assert r["subjects"] == ["Bibliothèques virtuelles -- Thèses et écrits académiques"]
    assert r["keywords"] == ["Numérisation", "Digitization"]
    assert r["classification"] == ["Dewey 025.04", "TEF 004"]
    assert r["other_titles"] == ["Digital libraries"]
    assert "ABSTRACT_FR" in r["abstract"] and "digital libraries" in r["abstract"]
    assert r["notes"] and r["physical_description"] == "1 vol. (245 p.)"


def test_book_record_210_and_parts(srv, replay):
    replay(sru(2, "book", "ebook"))
    book, ebook = srv.search_sudoc("mti=jardin japonais")["results"]
    assert book["title"] == "Le jardin japonais. Tome 2. Les mousses"
    assert (book["doc_type"], book["publisher"], book["place"], book["year"]) == ("livre", "Flammarion", "Paris", 1995)
    assert book["series"] == "Jardins du monde"
    assert book["contributors"] == [{"name": "Durand, Paul", "role": "traducteur"}]
    assert "notes" not in book and "thesis" not in book            # empty / full-only fields omitted
    assert ebook["doc_type"] == "livre électronique"


def test_search_abstract_truncated(srv, replay, monkeypatch):
    monkeypatch.setattr(srv, "ABSTRACT_CAP", 20)
    replay(sru(1, "thesis"))
    r = srv.search_sudoc("tou=x")["results"][0]
    assert r["abstract"].endswith("[…]") and len(r["abstract"]) < 40
    assert "notes" not in r


# ── query building and encoding ───────────────────────────────────────────────

def test_filters_and_encoding(srv, replay):
    calls = replay(sru(25, "thesis"))
    out = srv.search_sudoc("mti=bibliothèques numériques", max_results=1, doc_type="these",
                           language="fre", country="jp", year_from=2015, sort="date_desc")
    assert out["query_used"] == ("mti=bibliothèques numériques and tdo=y and lan=fre "
                                 "and pai=jp and apu=>=2015")
    assert "apu%3D%3E%3D2015" in calls[-1]                  # guide, série D
    assert "&sortKeys=YOP%2Cpica%2C0%2C%2C" in calls[-1]
    assert "maximumRecords=1&startRecord=1" in calls[-1]
    assert out["next_start"] == 2 and out["error"] is None


def test_encode(srv):
    e = srv._encode('per=eco,umberto and apu=>=2010 | res="vers blancs" & #x / cot=839.7*')
    assert e == ("per%3Deco%2Cumberto%20and%20apu%3D%3E%3D2010%20%7C%20res%3D%22vers%20blancs%22"
                 "%20%26%20%23x%20%2F%20cot%3D839.7*")
    assert srv._encode("mti%3Djardins+japonais") == "mti%3Djardins%20japonais"


@pytest.mark.parametrize("kw,expected", [
    ({"language": "per"}, 'lai="per"'),        # code égal à une clé d'index : guillemets
    ({"language": "en"}, "lan=eng"),
    ({"country": "uk"}, "pay=gb"),
    ({"year_from": 2000, "year_to": 2000}, "apu=2000"),
    ({"year_from": 2010, "year_to": 2000}, "apu=2000-2010"),
    ({"year_to": 1800}, "apu=<=1800"),
    ({"doc_type": "ebook"}, "tdo=o"),
])
def test_limitations(srv, kw, expected):
    full, err, _ = srv._build_query("tou=x", **kw)
    assert err is None and full == f"tou=x and {expected}"


@pytest.mark.parametrize("query,fragment", [
    ("titre=x", "inconnue"), ("tdo=y", "que des limitations"), ("", "vide")])
def test_rejected_queries(srv, query, fragment):
    assert fragment in srv.search_sudoc(query)["error"]


def test_bare_query_goes_to_tou(srv, replay):
    replay(sru(3, "book"))
    out = srv.count_records("jardins japonais")
    assert out["query_used"] == "tou=jardins japonais" and out["total_found"] == 3 and out["notes"]


def test_bad_sort_and_doc_type(srv):
    assert "sort inconnu" in srv.search_sudoc("tou=x", sort="newest")["error"]
    assert "doc_type inconnu" in srv.search_sudoc("tou=x", doc_type="zz")["error"]


# ── errors, zero results, pagination ──────────────────────────────────────────

def test_diagnostic_is_an_error(srv, replay):
    replay(sru(0, diag='<diag:diagnostics><diag:diagnostic><diag:uri>info:srw/diagnostic/1/10'
                      '</diag:uri><diag:details>bad</diag:details></diag:diagnostic></diag:diagnostics>'))
    out = srv.search_sudoc("mti=(abc")
    assert "diagnostic 10" in out["error"] and "syntaxe" in out["error"]


def test_diagnostic_zero_of_the_guide_is_ignored(srv, replay):
    replay(sru(65, "book", diag="<diag:diagnostics><diag:uri>info:srw/diagnostic/1/0</diag:uri></diag:diagnostics>"))
    out = srv.search_sudoc("aut=blixen and mti=afri*")
    assert out["error"] is None and out["total_found"] == 65


def test_diagnostic_61_with_zero_hits_is_an_empty_result(srv, replay):
    # Réponse réelle du Sudoc pour une requête sans notice.
    replay(sru(0, diag='<diag:diagnostics><diag:diagnostic><diag:uri>info:srw/diagnostic/1/61'
                      '</diag:uri><diag:details>Number of hits: 0. First record: 1</diag:details>'
                      '<diag:message>First record position out of range</diag:message>'
                      '</diag:diagnostic></diag:diagnostics>'))
    out = srv.search_sudoc("per=bloch isabelle")
    assert out["error"] is None and out["total_found"] == 0
    assert "per=bloch,isabelle" in out["hint"] and "aut=bloch isabelle" in out["hint"]
    assert srv.count_records("mti=zzqxwv")["error"] is None


@pytest.mark.parametrize("query,expected", [
    ("per=Bloch, Isabelle", "per=Bloch,Isabelle"),
    ('per="bloch, isabelle" and mti=image', 'per="bloch,isabelle" and mti=image'),
    ("aut=bloch, isabelle", "aut=bloch, isabelle"),
])
def test_per_comma_normalized(srv, query, expected):
    full, err, _ = srv._build_query(query)
    assert err is None and full == expected


@pytest.mark.parametrize("query,expected", [
    ("vma=intelligence artificielle", 'vma="intelligence artificielle*"'),
    ("vma=intelligence artificielle* and mti=bibliotheques",
     'vma="intelligence artificielle*" and mti=bibliotheques'),
    ("mti=x or (org=telecom paris)", 'mti=x or (org="telecom paris*")'),
    ("per=de gaulle, charles", 'per="de gaulle,charles*"'),
    ('vma="intelligence artificielle"', 'vma="intelligence artificielle"'),
    ("vma=intelligence", "vma=intelligence"),
    ("per=bloch isabelle", "per=bloch isabelle"),
    ("mti=intelligence artificielle", "mti=intelligence artificielle"),
])
def test_phrase_values_quoted(srv, query, expected):
    full, err, _ = srv._build_query(query)
    assert err is None and full == expected


def test_title_sort_mark_and_marc8_diacritic(srv):
    assert srv._clean_title("L'@\u0301etranger") == "L'étranger"
    assert srv._clean_title("Le\x88 @Proces") == "Le Proces"
    assert srv._clean_title("e\u0301te\u0301") == "été"


def test_zero_results_hint(srv, replay):
    replay(sru(0))
    out = srv.search_sudoc('vma="Bibliothèques numériques" and mti=a b c d', doc_type="y")
    assert out["error"] is None and out["total_found"] == 0
    for tip in ("retirer les accents", "index phrase", "scan_index", "guillemets",
                "2 ou 3 mots", "relâcher les filtres"):
        assert tip in out["hint"]


def test_http_failure(srv, replay):
    replay(b"", status=503)
    assert "503" in srv.search_sudoc("tou=x")["error"]


def test_last_page_has_no_next_start(srv, replay):
    replay(sru(2, "book", "ebook"))
    assert "next_start" not in srv.search_sudoc("tou=x", start=1, max_results=2)


# ── grouping ──────────────────────────────────────────────────────────────────

def test_group_editions(srv, replay):
    replay(sru(3, "book", "ebook", "thesis"))
    out = srv.search_sudoc("tou=x", group_editions=True)
    assert out["returned"] == 2
    assert out["results"][0]["other_editions"] == [
        {"ppn": "190477008", "doc_type": "livre électronique", "year": 2012,
         "publisher": "Flammarion numérique"}]
    assert "next_start" not in out        # 3 fetched of 3: paging counts fetched records


# ── lookups ───────────────────────────────────────────────────────────────────

def test_lookup_many_ppns(srv, replay):
    calls = replay(sru(1, "book"))
    out = srv.lookup_by_ppn(["070685045", "190477008"])
    assert query_of(calls[-1]) == "ppn=070685045 or ppn=190477008"
    assert out["returned"] == 1 and out["not_found"] == ["190477008"]


def test_lookup_bad_ppn(srv):
    assert "invalide" in srv.lookup_by_ppn("123")["error"]


def test_isbn_variants(srv, replay):
    assert srv._isbn_variants("978-2-07-036024-5") == ["9782070360245", "2070360245"]
    assert srv._isbn_variants("2-08-160375-6") == ["2081603756", "9782081603752"]
    assert srv._isbn_variants("12") is None
    calls = replay(sru(1, "book"))
    srv.lookup_by_isbn("2-08-160375-6")
    assert query_of(calls[-1]) == "isb=2081603756 or isb=9782081603752"


# ── holdings and scan ─────────────────────────────────────────────────────────

def test_holdings(srv, replay):
    calls = replay((FIX / "multiwhere.json").read_bytes())
    out = srv.get_holdings("070685045, 190477008, 02750806X")
    assert calls[-1] == ("https://www.sudoc.fr/services/multiwhere/"
                         "070685045,190477008,02750806X&format=text/json")
    a, b, c = out["results"]
    assert a["libraries_count"] == 2 and a["libraries"][0] == {
        "rcr": "751052105", "name": "PARIS-BIS, Bibliothèque interuniversitaire de la Sorbonne"}
    assert b["libraries_count"] == 1                    # single library: dict, not list
    assert c == {"ppn": "02750806X", "libraries_count": 0}
    assert out["total_found"] == 2 and out["error"] is None


def test_scan(srv, replay):
    calls = replay(b'<srw:scanResponse xmlns:srw="http://www.loc.gov/zing/srw/"><srw:terms>'
                   b"<srw:term><srw:value></srw:value><srw:displayTerm>eco, umberto</srw:displayTerm>"
                   b"<srw:numberOfRecords>812</srw:numberOfRecords></srw:term></srw:terms></srw:scanResponse>")
    out = srv.scan_index("PER", "eco,u", maximum_terms=500)
    assert "scanClause=per%3Deco%2Cu" in calls[-1] and "maximumTerms=100" in calls[-1]
    assert out["results"] == [{"term": "eco, umberto", "count": 812}]
    assert "inconnu" in srv.scan_index("xyz", "a")["error"]
    srv.scan_index("vma", "intelligence artificielle")
    assert "scanClause=vma%3D%22intelligence%20artificielle%22" in calls[-1]


def test_tool_list(srv):
    import asyncio
    names = [t.name for t in asyncio.run(srv.mcp.list_tools())]
    assert names == ["search_sudoc", "lookup_by_ppn", "lookup_by_isbn", "count_records",
                     "get_holdings", "scan_index"]
    assert json  # keep import used
