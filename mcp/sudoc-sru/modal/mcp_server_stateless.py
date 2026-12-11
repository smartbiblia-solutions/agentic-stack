"""Sudoc SRU MCP server — Modal deployment.

A **standalone duplicate** of the canonical server, `../mcp_server.py`, built on
the shape of Modal's own FastMCP example: nothing is mounted into the image and
nothing is imported from the parent folder. Everything the server needs is
defined inside `make_mcp_server()`, including its runtime imports — Modal loads
this file on the local machine to build the app, where `fastmcp` and `httpx` are
not installed, so a top-level import of either would break `modal deploy`.

The body of `make_mcp_server()` is GENERATED from `../mcp_server.py` by
`../scripts/sync_copies.py` — do not edit it by hand: change the canonical
server, rerun the script, commit both files.

Tools served: `search_sudoc`, `lookup_by_ppn`, `lookup_by_isbn`, `count_records`, `scan_index`.

  # Ephemeral deployment that reloads on save
  uvx modal serve mcp/sudoc-sru/modal/mcp_server_stateless.py

  # List the deployed tools (and optionally call one)
  uvx modal run mcp/sudoc-sru/modal/mcp_server_stateless.py::test_tool

  # Persistent deployment
  uvx modal deploy mcp/sudoc-sru/modal/mcp_server_stateless.py

The MCP endpoint is the printed URL with `/mcp/` appended:

    https://<workspace>--smartbiblia-mcp-sudoc-sru-web.modal.run/mcp/

Modal load-balances one URL across containers that come and go, so the transport
is built **stateless** (`stateless_http=True`): a new transport per request, no
session pinned to a replica — the same mode as
`mcp_server.py --transport http --stateless`. A stateless response carries no
`mcp-session-id` header, which is how to check the mode of a running server.

Environment: none. The Abes SRU service is public and anonymous.
"""

import modal

APP_NAME = "smartbiblia-mcp-sudoc-sru"

image = modal.Image.debian_slim(python_version="3.12").uv_pip_install(
    "fastapi>=0.115",
    "fastmcp>=3.4,<4",  # keep in step with the pin in ../mcp_server.py
    "httpx",
)

app = modal.App(APP_NAME, image=image)

# No credential to pass. `SECRETS` stays declared so the two functions below
# read the same as every other server in this repository.
SECRETS: list[modal.Secret] = []


def make_mcp_server():
    """Build the FastMCP server served by `web()`.

    The body is `../mcp_server.py` without its argparse layer: each tuning flag
    becomes the constant below at exactly its default value, which is what
    `uv run mcp_server.py` with no flag selects. Endpoint and credentials stay
    environment-based, so a `modal.Secret` configures this deployment the way
    `.env` configures the container.
    """
    import json
    import random
    import re
    import time
    import unicodedata
    import urllib.parse
    import xml.etree.ElementTree as ET
    from typing import Any

    import httpx
    from fastmcp import FastMCP

    HTTP_TIMEOUT   = 30.0
    MAX_RETRIES    = 3
    BACKOFF_BASE   = 1.0
    BACKOFF_FACTOR = 2.0
    JITTER_MAX     = 0.25
    TRACE_DEFAULT  = False

    SRU_BASE_URL = "https://www.sudoc.abes.fr/cbs/sru/"
    SRW          = "{http://www.loc.gov/zing/srw/}"
    DIAG         = "{http://www.loc.gov/zing/srw/diagnostic/}"

    # Plafonds : une page de search_sudoc est lue par un LLM, pas par un script.
    MAX_PAGE      = 50     # notices par appel de search_sudoc (le SRU accepte 1000)
    MAX_PPN_BATCH = 50     # PPN par appel de lookup_by_ppn
    MAX_SCAN      = 100    # termes par appel de scan_index
    ABSTRACT_CAP  = 600    # caractères de résumé dans une page de résultats
    LIST_CAP      = 10     # sujets / mots-clés par notice dans une page de résultats

    # ══════════════════════════════════════════════════════════════════════════════
    # SECTION : vocabulaire du SRU Sudoc (guide Abes, annexes)
    # ══════════════════════════════════════════════════════════════════════════════

    # Clés d'index → type (numérique / mot / phrase).
    INDEXES: dict[str, str] = {
        # numéros
        "ppn": "numérique", "num": "numérique", "isb": "numérique", "isn": "numérique",
        "nnt": "numérique", "sou": "numérique", "ocn": "numérique", "doi": "numérique",
        # titre
        "mti": "mot", "tco": "phrase", "tab": "phrase", "col": "mot",
        # auteur
        "aut": "mot", "per": "phrase", "org": "phrase",
        # sujet
        "msu": "mot", "vma": "phrase", "fgr": "mot", "msa": "mot", "mee": "mot",
        # notes
        "nth": "mot", "res": "mot", "lva": "mot", "fir": "mot", "rec": "mot",
        # exemplaires
        "rbc": "numérique", "pcp": "mot", "rpc": "mot", "bqt": "mot", "cot": "phrase",
        # autres
        "tou": "mot", "edi": "mot",
    }
    PHRASE_INDEXES = {k for k, v in INDEXES.items() if v == "phrase"}
    # Index mot à essayer quand un index phrase ne trouve rien.
    WORD_FALLBACK = {"tco": "mti", "tab": "mti", "per": "aut", "org": "aut",
                     "vma": "msu", "cot": "tou"}
    # Limitations : jamais seules dans une requête (guide, « Clés de recherche »).
    LIMITS = {"tdo", "lan", "lai", "pay", "pai", "apu"}

    TDO = {
        "a": "articles", "b": "monographies imprimées", "f": "manuscrits",
        "g": "enregistrements sonores musicaux", "i": "images fixes",
        "k": "cartes", "m": "partitions", "n": "enregistrements sonores non musicaux",
        "o": "monographies électroniques", "t": "périodiques et collections",
        "v": "documents audiovisuels", "x": "objets, multimédia",
        "y": "thèses (version de soutenance, imprimées et électroniques)",
    }
    # Synonymes acceptés pour doc_type, pour les modèles qui ne connaissent pas les codes.
    TDO_ALIASES = {
        "article": "a", "articles": "a",
        "livre": "b", "livres": "b", "book": "b", "books": "b", "monographie": "b",
        "manuscrit": "f", "manuscript": "f",
        "image": "i", "carte": "k", "map": "k", "partition": "m", "score": "m",
        "ebook": "o", "e-book": "o", "livre electronique": "o", "livre électronique": "o",
        "periodique": "t", "périodique": "t", "revue": "t", "journal": "t", "serial": "t",
        "audiovisuel": "v", "video": "v", "vidéo": "v",
        "these": "y", "thèse": "y", "theses": "y", "thèses": "y", "thesis": "y",
    }
    # Les 10 langues et 11 pays qui passent par LAN / PAY ; tous les autres par LAI / PAI.
    LAN_CODES = {"ger", "eng", "spa", "fre", "ita", "lat", "dut", "pol", "por", "rus"}
    LANG_ALIASES = {"fra": "fre", "deu": "ger", "nld": "dut", "fr": "fre", "en": "eng",
                    "de": "ger", "es": "spa", "it": "ita", "la": "lat", "nl": "dut",
                    "pl": "pol", "pt": "por", "ru": "rus"}
    PAY_CODES = {"de", "be", "ca", "es", "us", "fr", "it", "nl", "gb", "ru", "ch"}

    # Codes de fonction UNIMARC ($4) les plus fréquents dans le Sudoc.
    ROLES = {
        "070": "auteur", "340": "éditeur scientifique", "730": "traducteur",
        "080": "préfacier", "440": "illustrateur", "651": "directeur de publication",
        "727": "directeur de thèse", "555": "membre du jury", "956": "président du jury",
        "958": "rapporteur", "295": "établissement de soutenance",
        "996": "école doctorale", "981": "laboratoire", "985": "partenaire de recherche",
        "995": "établissement de cotutelle", "710": "rédacteur", "650": "éditeur commercial",
    }

    # ══════════════════════════════════════════════════════════════════════════════
    # SECTION : construction et encodage des requêtes
    # ══════════════════════════════════════════════════════════════════════════════

    _CLAUSE = re.compile(r"(?<![\w.])(?:pica\.)?([A-Za-z]+)\s*=")

    def _index_keys(query: str) -> list[str]:
        """Clés d'index (ou de limitation) écrites dans la requête, hors expressions entre guillemets."""
        unquoted = re.sub(r'"[^"]*"', " ", query)
        return [k.lower() for k in _CLAUSE.findall(unquoted)]

    def _encode(raw: str) -> str:
        """
        Encode une requête en syntaxe naturelle pour le paramètre `query=`.

        Toute la chaîne est encodée en RFC 3986 (`=` → %3D, `"` → %22, `,` → %2C,
        `/` → %2F, `|` → %7C, `>` → %3E, `<` → %3C, `&` → %26, `#` → %23, espace →
        %20…) ; seul `*`, la troncature, reste tel quel. Une requête déjà encodée
        (elle contient des séquences %XX) est d'abord décodée, pour ne pas être
        encodée deux fois. `+`, synonyme de `and` pour le Sudoc, devient une espace.
        """
        s = raw.strip()
        if re.search(r"%[0-9A-Fa-f]{2}", s):
            s = urllib.parse.unquote(s)
        s = re.sub(r"\s*\+\s*", " ", s)
        return urllib.parse.quote(s, safe="*")

    _PHRASE_CLAUSE = re.compile(
        r'(?<![\w.])((?:pica\.)?(' + "|".join(sorted(PHRASE_INDEXES)) + r'))\s*=\s*'
        r'(?!["\s])(.+?)(?=\s+(?:and|or|not)\s|\s*\)|$)', re.I)

    def _quote_phrases(q: str) -> str:
        """
        Un index phrase (vma, org, tco…) compare la valeur à la vedette entière : sans
        guillemets, « vma=intelligence artificielle » ne trouve rien, alors que
        « vma="intelligence artificielle*" » trouve la vedette et ses subdivisions.
        Les valeurs de plusieurs mots sont donc mises entre guillemets et tronquées.
        """
        def fix(m: re.Match) -> str:
            value = m.group(3).strip()
            # per sans virgule (« bloch isabelle ») : l'ordre nom/prénom est inconnu,
            # l'indice de zéro résultat propose « nom,prénom » ou aut=.
            if " " not in value or (m.group(2).lower() == "per" and "," not in value):
                return m.group(0)
            return f'{m.group(1)}="{value.rstrip("*")}*"'
        return _PHRASE_CLAUSE.sub(fix, q)

    def _build_query(
        query: str,
        *,
        doc_type: str | None = None,
        language: str | None = None,
        country: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> tuple[str | None, str | None, list[str]]:
        """
        Valide la requête et lui ajoute les limitations.

        Renvoie (requête complète, erreur, remarques). Une requête sans clé d'index
        est cherchée dans tous les mots (`tou=`) ; une clé inconnue est refusée avec
        la liste des clés valides, au lieu d'un échec silencieux côté serveur.
        """
        notes: list[str] = []
        q = (query or "").strip()
        if not q:
            return None, "Requête vide.", notes
        keys = _index_keys(urllib.parse.unquote(q) if "%" in q else q)
        if not keys:
            q = f"tou={q}"
            notes.append("Aucun index dans la requête : recherche dans tous les mots (tou=).")
            keys = ["tou"]
        unknown = sorted({k for k in keys if k not in INDEXES and k not in LIMITS})
        if unknown:
            return None, (
                f"Clé(s) d'index inconnue(s) : {', '.join(unknown)}. Index valides : "
                f"{', '.join(INDEXES)} ; limitations : {', '.join(sorted(LIMITS))}."
            ), notes
        if all(k in LIMITS for k in keys):
            return None, ("Une requête ne peut pas contenir que des limitations (tdo, lan, lai, "
                          "pay, pai, apu) : ajoutez au moins un index, par ex. tou=… ."), notes

        # L'index per range les noms sous la forme « nom,prénom » sans espace après la
        # virgule : « per=Bloch, Isabelle » ne trouve rien, « per=bloch,isabelle » trouve.
        normalized = re.sub(r'(\bper\s*=\s*"?[^",=]*?)\s*,\s+', r"\1,", q, flags=re.I)
        if normalized != q:
            q = normalized
            notes.append("Index per : espace après la virgule retiré (forme du catalogue « nom,prénom »).")

        quoted = _quote_phrases(q)
        if quoted != q:
            q = quoted
            notes.append("Index phrase : valeur de plusieurs mots mise entre guillemets et tronquée "
                         "(sans guillemets le Sudoc ne trouve rien ou presque) : " + q)

        limitations: list[str] = []
        if doc_type:
            code = doc_type.strip().lower()
            code = TDO_ALIASES.get(code, code)
            if code not in TDO:
                return None, (f"doc_type inconnu : '{doc_type}'. Codes : "
                              + ", ".join(f"{k}={v}" for k, v in TDO.items())), notes
            limitations.append(f"tdo={code}")
        if language:
            code = language.strip().lower()
            code = LANG_ALIASES.get(code, code)
            if not re.fullmatch(r"[a-z]{3}", code):
                return None, (f"language : code ISO 639-2/3 à 3 lettres attendu (fre, eng, ger…), "
                              f"reçu '{language}'."), notes
            # Un terme égal à une clé d'index doit être entre guillemets (ex. persan : lai="per").
            value = f'"{code}"' if code in INDEXES or code in LIMITS else code
            limitations.append(f"lan={value}" if code in LAN_CODES else f"lai={value}")
        if country:
            code = country.strip().lower()
            if code == "uk":
                code = "gb"
            if not re.fullmatch(r"[a-z]{2}", code):
                return None, f"country : code ISO 3166 à 2 lettres attendu (fr, de, jp…), reçu '{country}'.", notes
            limitations.append(f"pay={code}" if code in PAY_CODES else f"pai={code}")
        if year_from is not None and year_to is not None:
            if year_from > year_to:
                year_from, year_to = year_to, year_from
            limitations.append(f"apu={year_from}" if year_from == year_to
                               else f"apu={year_from}-{year_to}")
        elif year_from is not None:
            limitations.append(f"apu=>={year_from}")   # encodé apu%3D%3E%3D2010, forme du guide
        elif year_to is not None:
            limitations.append(f"apu=<={year_to}")

        # Les opérateurs ont tous la même priorité et s'appliquent de gauche à droite :
        # « a or b and tdo=y » vaut « (a or b) and tdo=y ». Inutile de parenthéser.
        full = q if not limitations else q + " and " + " and ".join(limitations)
        return full, None, notes

    # Clés de tri annoncées par l'opération explain du SRU Sudoc (sortkeyInfo), au format
    # SRU 1.1 « clé,schéma,ascendant(1/0),casse,valeur manquante ».
    SORT_KEYS = {
        "relevance": "RLV,pica,0,,",
        "date_desc": "YOP,pica,0,,",
        "date_asc": "YOP,pica,1,,",
        "title": "title,dc,1,,",
        "author": "creator,dc,1,,",
    }

    def _search_url(query: str, *, start: int = 1, maximum: int = 10, sort: str | None = None) -> str:
        url = (f"{SRU_BASE_URL}?operation=searchRetrieve&version=1.1&recordSchema=unimarc"
               f"&maximumRecords={maximum}&startRecord={start}&query={_encode(query)}")
        if sort:
            url += "&sortKeys=" + urllib.parse.quote(SORT_KEYS[sort], safe="")
        return url

    # ══════════════════════════════════════════════════════════════════════════════
    # SECTION : HTTP layer — retry / backoff (synchrone, httpx)
    # ══════════════════════════════════════════════════════════════════════════════

    # Un seul client poolé pour le processus : httpx.get() reconstruirait le pool —
    # et rejouerait la poignée de main TLS — à chaque appel.
    # User-Agent explicite : certains pare-feu applicatifs rejettent l'agent par défaut
    # des bibliothèques HTTP. httpx lit HTTPS_PROXY / HTTP_PROXY dans l'environnement
    # (trust_env) : c'est le moyen de faire passer les appels par un relais quand
    # l'hébergeur (Hugging Face, Modal, cloud) n'atteint pas les serveurs de l'Abes.
    USER_AGENT = "sudoc-sru-mcp/1.0 (+https://github.com/smartbiblia-solutions/agentic-stack)"
    HTTP = httpx.Client(timeout=HTTP_TIMEOUT, follow_redirects=True,
                        headers={"User-Agent": USER_AGENT})

    def _backoff_sleep(attempt: int) -> float:
        """Délai exponentiel avec gigue aléatoire."""
        base = BACKOFF_BASE * (BACKOFF_FACTOR ** attempt)
        jitter = random.uniform(0.0, JITTER_MAX) if JITTER_MAX > 0 else 0.0
        return base + jitter

    def _should_retry(status_code: int) -> bool:
        """Codes HTTP qui méritent un retry (erreurs transitoires)."""
        return status_code in (429, 500, 502, 503, 504)

    class SruError(Exception):
        """Échec d'un appel SRU, avec un message lisible par un agent."""

    def _fetch(url: str, trace: list[dict] | None, service: str = "Sudoc SRU") -> bytes:
        """GET avec retry exponentiel (429, 5xx, timeouts, erreurs de connexion) ; renvoie le corps."""
        started = time.perf_counter()
        last = ""
        for attempt in range(MAX_RETRIES):
            t0 = time.perf_counter()
            if trace is not None:
                trace.append({"event": "http_request", "url": url, "attempt": attempt + 1})
            try:
                resp = HTTP.get(url)
            except (httpx.TimeoutException, httpx.TransportError) as e:
                last = f"{type(e).__name__}: {e}"
                if trace is not None:
                    trace.append({"event": "http_error", "attempt": attempt + 1, "message": last})
                if attempt < MAX_RETRIES - 1:
                    time.sleep(_backoff_sleep(attempt))
                    continue
                raise SruError(f"{service} injoignable après {MAX_RETRIES} tentatives ({last}).") from e
            if trace is not None:
                trace.append({"event": "http_response", "status_code": resp.status_code,
                              "elapsed_ms": int((time.perf_counter() - t0) * 1000)})
            if resp.status_code == 200:
                if trace is not None:
                    trace.append({"event": "http_success",
                                  "total_elapsed_ms": int((time.perf_counter() - started) * 1000)})
                return resp.content
            last = f"HTTP {resp.status_code}"
            if _should_retry(resp.status_code) and attempt < MAX_RETRIES - 1:
                time.sleep(_backoff_sleep(attempt))
                continue
            raise SruError(f"{service} : {last} sur {url}")
        raise SruError(f"{service} : échec après {MAX_RETRIES} tentatives ({last}).")

    def _get_xml(url: str, trace: list[dict] | None) -> ET.Element:
        """
        Réponse SRU parsée. Les diagnostics SRU, renvoyés en HTTP 200 dans
        <diag:diagnostics>, deviennent une SruError quand la réponse ne contient
        aucune notice : une requête mal formée ne passe pas pour un résultat vide.
        """
        try:
            root = ET.fromstring(_fetch(url, trace))
        except ET.ParseError as e:
            raise SruError(f"Réponse SRU illisible (XML invalide) : {e}") from e
        diags = _diagnostics(root)
        # Sans aucune notice, le Sudoc renvoie le diagnostic 61 (« First record position
        # out of range ») : c'est un résultat vide, pas une requête refusée.
        diags = [d for d in diags if not re.match(r"diagnostic 61\b", d)]
        if diags and _total(root) == 0:
            raise SruError("Le Sudoc a refusé la requête : " + " ; ".join(diags))
        return root

    # Diagnostics SRU 1.1 fréquents (liste LOC), traduits pour l'agent.
    _DIAG_HINTS = {
        "1": "erreur générale du serveur",
        "10": "erreur de syntaxe dans la requête (parenthèse, guillemet ou opérateur mal placé)",
        "16": "index non reconnu",
        "19": "relation non reconnue pour cet index",
        "27": "terme de recherche vide",
        "61": "startRecord au-delà du nombre de résultats",
    }

    def _diagnostics(root: ET.Element) -> list[str]:
        out = []
        # Forme standard <diag:diagnostics><diag:diagnostic><diag:uri>… ; le guide Abes
        # montre aussi <diag:diagnostics><diag:uri>… sans élément intermédiaire.
        blocks = list(root.iter(f"{DIAG}diagnostic")) + [
            d for d in root.iter(f"{DIAG}diagnostics") if d.find(f"{DIAG}uri") is not None]
        for d in blocks:
            uri = (d.findtext(f"{DIAG}uri") or "").strip()
            code = uri.rsplit("/", 1)[-1]
            if uri.endswith("/1/0"):
                # Le guide montre ce diagnostic « 0 » dans une réponse réussie : ce n'est pas une erreur.
                continue
            details = (d.findtext(f"{DIAG}details") or "").strip()
            message = (d.findtext(f"{DIAG}message") or "").strip()
            text = message or _DIAG_HINTS.get(code, "")
            out.append(", ".join(x for x in (f"diagnostic {code}" if code else uri, text, details) if x))
        return out

    def _total(root: ET.Element) -> int:
        el = root.find(f".//{SRW}numberOfRecords")
        try:
            return int(el.text) if el is not None and el.text else 0
        except ValueError:
            return 0

    # ══════════════════════════════════════════════════════════════════════════════
    # SECTION : UNIMARC parsing
    # ══════════════════════════════════════════════════════════════════════════════
    #
    # Le SRU renvoie l'UNIMARC encapsulé en XML : <record><leader/><controlfield
    # tag="001"/><datafield tag="200" ind1 ind2><subfield code="a"/>…</datafield>…
    #
    # Zones lues :
    #   001 PPN · 010 $a ISBN · 011 $a ISSN · 017 $a DOI ($2 DOI) · 029 $b NNT
    #   100 $a/9-12 année · 101 $a langues · 200 $a $e $h $i titre · 214 / 210
    #   publication (214 depuis RDA-FR, 210 avant) · 215 $a description · 225 / 410
    #   collection · 300 / 320 notes · 328 note de thèse · 330 $a résumé
    #   510 $a titre parallèle · 541 $a titre traduit · 600-608 sujets · 610 mots-clés
    #   676 $a Dewey · 686 $a autres classifications · 700-702 personnes et
    #   710-712 collectivités ($3 PPN IdRef, $4 code de fonction) · 856 $u URL
    #
    # Zone 328 (note de thèse) : $b type de diplôme, $c discipline, $e établissement,
    # $d année de soutenance, $a note non structurée (notices anciennes).

    def _local(tag: str) -> str:
        return tag.split("}", 1)[-1]

    def _unimarc_root(record_data_el: ET.Element) -> ET.Element | None:
        """Extrait l'élément <record> UNIMARC depuis le wrapper <srw:recordData>."""
        for elem in record_data_el.iter():
            if _local(elem.tag) == "record" and any(
                _local(c.tag) in {"datafield", "controlfield"} for c in elem
            ):
                return elem
        return None

    class _Rec:
        """Index des zones d'une notice UNIMARC, construit une fois par notice."""

        def __init__(self, record: ET.Element):
            self.leader = ""
            self.ctrl: dict[str, str] = {}
            self.fields: dict[str, list[ET.Element]] = {}
            for el in record:
                name = _local(el.tag)
                if name == "leader":
                    self.leader = el.text or ""
                elif name == "controlfield":
                    self.ctrl.setdefault(el.get("tag", ""), (el.text or "").strip())
                elif name == "datafield":
                    self.fields.setdefault(el.get("tag", ""), []).append(el)

        def dfs(self, *tags: str) -> list[ET.Element]:
            return [df for t in tags for df in self.fields.get(t, [])]

        def all(self, tag: str, code: str) -> list[str]:
            return [v for df in self.dfs(tag) for v in _sub(df, code)]

        def first(self, tags: tuple[str, ...] | str, code: str) -> str | None:
            for t in (tags,) if isinstance(tags, str) else tags:
                vals = self.all(t, code)
                if vals:
                    return vals[0]
            return None

    def _sub(df: ET.Element, code: str) -> list[str]:
        out = []
        for sf in df:
            if _local(sf.tag) == "subfield" and sf.get("code") == code:
                v = (sf.text or "").strip()
                if v:
                    out.append(v)
        return out

    def _sub1(df: ET.Element, code: str) -> str | None:
        vals = _sub(df, code)
        return vals[0] if vals else None

    def _clean(s: str) -> str:
        # Le Sudoc marque les articles non classants par des caractères NSB/NSE.
        return re.sub(r"[\x88\x89\x98\x9c]", "", s).strip(" /:;,.")

    def _clean_title(s: str) -> str:
        """
        Titres hérités de conversions anciennes : « @ » marque le début du tri
        (« L'@́etranger ») et le diacritique précède sa lettre, à la manière MARC-8.
        """
        s = _clean(s).replace("@", "")
        s = unicodedata.normalize("NFC", s)
        s = re.sub(r"(?<![^\W\d_])([\u0300-\u036f]+)([^\W\d_])", r"\2\1", s)
        return unicodedata.normalize("NFC", s)

    def _dedupe(items: list) -> list:
        seen, out = set(), []
        for x in items:
            key = repr(x)
            if key not in seen:
                seen.add(key)
                out.append(x)
        return out

    def _title(r: _Rec) -> str | None:
        df = (r.dfs("200") or [None])[0]
        if df is None:
            return None
        parts = [_clean_title(v) for v in _sub(df, "a")]
        title = " ; ".join(p for p in parts if p)
        for sub in _sub(df, "e"):
            title += f" : {_clean_title(sub)}"
        for code in ("h", "i"):          # numéro et titre de partie (volumes)
            for v in _sub(df, code):
                title += f". {_clean_title(v)}"
        return title or None

    def _publication(r: _Rec) -> tuple[str | None, str | None, str | None]:
        """(éditeur, lieu, date textuelle) — 214 (RDA-FR) prioritaire, puis 210."""
        # En 214, l'indicateur 2 donne la fonction : 1 = publication.
        zones = sorted(r.dfs("214"), key=lambda df: df.get("ind2") != "1") + r.dfs("210")
        for df in zones:
            pub, place, date = _sub1(df, "c"), _sub1(df, "a"), _sub1(df, "d")
            if pub or place or date:
                return (_clean(pub) if pub else None, _clean(place) if place else None, date)
        return None, None, None

    def _year(r: _Rec, date_text: str | None) -> int | None:
        raw = r.first("100", "a")
        if raw and len(raw) >= 13 and raw[9:13].isdigit():
            y = int(raw[9:13])
            if y > 0:
                return y
        m = re.search(r"\b(1[0-9]{3}|20[0-9]{2})\b", date_text or "")
        return int(m.group(1)) if m else None

    def _name(df: ET.Element, corporate: bool) -> str | None:
        a = _sub1(df, "a")
        if not a:
            return None
        if corporate:
            parts = [a] + _sub(df, "b")
            return ". ".join(_clean(p) for p in parts if p)
        b = _sub1(df, "b")
        return f"{_clean(a)}, {_clean(b)}" if b else _clean(a)

    def _people(r: _Rec) -> tuple[list[dict], list[dict], list[dict]]:
        """(auteurs, autres contributeurs, collectivités), avec PPN IdRef et fonction."""
        authors: list[dict] = []
        contributors: list[dict] = []
        orgs: list[dict] = []
        for tag in ("700", "701", "702", "710", "711", "712"):
            corporate = tag.startswith("71")
            for df in r.dfs(tag):
                name = _name(df, corporate)
                if not name:
                    continue
                entry: dict[str, Any] = {"name": name}
                idref = _sub1(df, "3")
                if idref:
                    entry["idref"] = idref
                codes = _sub(df, "4")
                role_code = codes[0] if codes else None
                if corporate:
                    if role_code:
                        entry["role"] = ROLES.get(role_code, role_code)
                    orgs.append(entry)
                elif role_code in (None, "070") and tag != "702":
                    authors.append(entry)
                else:
                    entry["role"] = ROLES.get(role_code, role_code) if role_code else "contributeur"
                    contributors.append(entry)
        return _dedupe(authors), _dedupe(contributors), _dedupe(orgs)

    _HEADING_CODES = set("abcdfjtxyz")

    def _subjects(r: _Rec) -> tuple[list[str], list[str], list[str]]:
        """(vedettes matière, mots-clés libres, indices de classification)."""
        subjects: list[str] = []
        for df in r.dfs("600", "601", "602", "604", "605", "606", "607", "608"):
            parts = [(sf.text or "").strip() for sf in df
                     if _local(sf.tag) == "subfield" and sf.get("code") in _HEADING_CODES]
            heading = " -- ".join(_clean(p) for p in parts if p)
            if heading:
                subjects.append(heading)
        keywords = [_clean(v) for v in r.all("610", "a")]
        classification = [f"Dewey {v}" for v in r.all("676", "a")]
        for df in r.dfs("686"):
            v, src = _sub1(df, "a"), _sub1(df, "2")
            if v:
                classification.append(f"{src} {v}" if src else v)
        return _dedupe(subjects), _dedupe([k for k in keywords if k]), _dedupe(classification)

    _LEADER_TYPES = {"a": "texte", "b": "manuscrit", "c": "partition", "d": "partition",
                     "e": "carte", "f": "carte", "g": "vidéo", "i": "son", "j": "musique",
                     "k": "image", "l": "ressource électronique", "m": "multimédia", "r": "objet"}

    def _doc_type(r: _Rec, is_thesis: bool) -> str:
        if is_thesis:
            return "thèse"
        lead6 = r.leader[6:7]
        lead7 = r.leader[7:8]
        electronic = lead6 == "l" or bool(r.dfs("135")) or "ceb" in r.all("183", "a")
        if lead7 == "a":
            return "article"
        if lead7 in ("s", "c"):
            return "périodique / collection" + (" électronique" if electronic else "")
        if lead6 in ("a", "l"):
            return "livre électronique" if electronic else "livre"
        return _LEADER_TYPES.get(lead6, "document")

    def _thesis(r: _Rec) -> dict | None:
        df = (r.dfs("328") or [None])[0]
        if df is None:
            return None
        t = {"type": _sub1(df, "b"), "discipline": _sub1(df, "c"),
             "institution": _sub1(df, "e"), "year": _sub1(df, "d")}
        if not any(t.values()):
            t["note"] = _sub1(df, "a")
        return {k: v for k, v in t.items() if v}

    def _compact(d: dict) -> dict:
        return {k: v for k, v in d.items() if v not in (None, "", [], {})}

    def _format_record(record: ET.Element, *, full: bool = False) -> dict:
        """
        Convertit une notice UNIMARC XML en dict compact (champs vides omis).

        `full=False` (pages de résultats) tronque le résumé et les listes de sujets ;
        `full=True` (lookup_by_ppn) rend tout, notes et description physique comprises.
        """
        r = _Rec(record)
        ppn = r.ctrl.get("001")
        # 029 $b : numéro national de thèse (année, code établissement, numéro).
        nnt = next((v.upper() for df in r.dfs("029") for v in _sub(df, "b")
                    if re.fullmatch(r"\d{4}[A-Za-z]{4}[A-Za-z0-9]{4}", v)), None)
        thesis = _thesis(r)
        publisher, place, date_text = _publication(r)
        authors, contributors, orgs = _people(r)
        subjects, keywords, classification = _subjects(r)
        doi = None
        for df in r.dfs("017"):
            if (_sub1(df, "2") or "").lower() == "doi" or df.get("ind1") == "7":
                doi = _sub1(df, "a")
                if doi:
                    break
        abstracts = r.all("330", "a")
        abstract = "\n\n".join(abstracts) if abstracts else None
        if abstract and not full and len(abstract) > ABSTRACT_CAP:
            abstract = abstract[:ABSTRACT_CAP].rsplit(" ", 1)[0] + " […]"
        series = r.first(("225", "410"), "a") or r.first("410", "t")

        out: dict[str, Any] = {
            "ppn": ppn,
            "url": f"https://www.sudoc.fr/{ppn}" if ppn else None,
            "doc_type": _doc_type(r, thesis is not None or nnt is not None),
            "title": _title(r),
            "other_titles": _dedupe([_clean(v) for v in r.all("510", "a") + r.all("541", "a")]),
            "authors": authors,
            "contributors": contributors,
            "organizations": orgs,
            "year": _year(r, date_text),
            "publisher": publisher,
            "place": place,
            "language": _dedupe(r.all("101", "a")),
            "isbn": _dedupe(r.all("010", "a")),
            "issn": r.first("011", "a"),
            "doi": doi,
            "nnt": nnt,
            "theses_fr_url": f"https://theses.fr/{nnt}" if nnt else None,
            "thesis": thesis,
            "series": _clean(series) if series else None,
            "abstract": abstract,
            "subjects": subjects if full else subjects[:LIST_CAP],
            "keywords": keywords if full else keywords[:LIST_CAP],
            "classification": classification,
            "urls": _dedupe(r.all("856", "u")),
        }
        if full:
            out["physical_description"] = r.first("215", "a")
            out["notes"] = r.all("300", "a") + r.all("320", "a")
        return _compact(out)

    def _records(root: ET.Element, *, full: bool = False) -> list[dict]:
        out = []
        for srw_rec in root.iter(f"{SRW}record"):
            rd = srw_rec.find(f"{SRW}recordData")
            if rd is None:
                continue
            unimarc = _unimarc_root(rd)
            if unimarc is not None:
                out.append(_format_record(unimarc, full=full))
        return out

    # ══════════════════════════════════════════════════════════════════════════════
    # SECTION : aide en cas de zéro résultat
    # ══════════════════════════════════════════════════════════════════════════════

    # ══════════════════════════════════════════════════════════════════════════════
    # SECTION : regroupement des éditions
    # ══════════════════════════════════════════════════════════════════════════════

    def _work_key(rec: dict) -> tuple[str, str]:
        """Clé d'œuvre : début du titre propre et nom du premier auteur, normalisés."""
        title = (rec.get("title") or "").split(" : ")[0].split(". ")[0]
        title = re.sub(r"[^a-z0-9 ]", " ", _strip_accents(title).lower())
        title = " ".join(title.split()[:8])
        people = rec.get("authors") or rec.get("organizations") or []
        author = _strip_accents(people[0]["name"].split(",")[0]).lower() if people else ""
        return title, author

    def _group_editions(records: list[dict]) -> list[dict]:
        """
        Regroupe dans une page les notices d'une même œuvre (même titre propre, même
        premier auteur) : imprimé et électronique, rééditions, réimpressions. La
        première notice reste ; les autres sont résumées dans `other_editions`.
        Les thèses ne sont jamais regroupées avec autre chose qu'une thèse.
        """
        groups: dict[tuple, dict] = {}
        out: list[dict] = []
        for rec in records:
            title, author = _work_key(rec)
            if not title:
                out.append(rec)
                continue
            key = (title, author, rec.get("doc_type") == "thèse")
            head = groups.get(key)
            if head is None:
                groups[key] = rec
                out.append(rec)
            else:
                head.setdefault("other_editions", []).append(_compact({
                    "ppn": rec.get("ppn"), "doc_type": rec.get("doc_type"),
                    "year": rec.get("year"), "publisher": rec.get("publisher")}))
        return out

    def _strip_accents(s: str) -> str:
        return "".join(c for c in unicodedata.normalize("NFD", s) if not unicodedata.combining(c))

    def _filtered(*filters: Any) -> bool:
        return any(f not in (None, "") for f in filters)

    def _zero_hint(query: str, filtered: bool) -> str:
        """Pistes concrètes pour élargir une requête sans résultat."""
        tips: list[str] = []
        if _strip_accents(query) != query:
            tips.append(f"retirer les accents (sans accent, le Sudoc trouve les deux formes) : "
                        f"{_strip_accents(query)}")
        m = re.search(r'\bper\s*=\s*"?([^",=]+?)"?(?=\s+(?:and|or|not)\b|$)', query, re.I)
        if m and "," not in m.group(1) and " " in m.group(1).strip():
            name = m.group(1).strip()
            tips.append(f"`per` attend « nom,prénom » sans espace après la virgule (ex. "
                        f"`per=bloch,isabelle`), ou utiliser l'index mot : `aut={name}`")
        for key in dict.fromkeys(_index_keys(query)):
            if key in PHRASE_INDEXES:
                tips.append(f"`{key}` est un index phrase qui exige la forme exacte : tronquer "
                            f"(`{key}=debut*`), vérifier la forme avec scan_index(index_key=\"{key}\"), "
                            f"ou passer à l'index mot `{WORD_FALLBACK[key]}`")
        if '"' in query:
            tips.append("retirer les guillemets (l'expression exacte est très restrictive)")
        words = re.sub(r'"[^"]*"|\b\w{3}\s*=|\b(and|or|not)\b', " ", query, flags=re.I).split()
        if len(words) > 3:
            tips.append("garder 2 ou 3 mots significatifs, ou relier des synonymes par `or`")
        if filtered:
            tips.append("relâcher les filtres (doc_type, language, country, années)")
        tips.append("chercher dans tous les mots (`tou=`) ou en anglais (`msa=`), ou tronquer (`mot*`)")
        return "Aucune notice. Pistes : " + " ; ".join(tips) + "."

    # ══════════════════════════════════════════════════════════════════════════════
    # SECTION : MCP server
    # ══════════════════════════════════════════════════════════════════════════════

    mcp = FastMCP(
        name="sudoc-sru",
        instructions=(
            "Sudoc : catalogue collectif des bibliothèques universitaires et de recherche "
            "françaises (Abes). Il signale surtout des livres, des thèses (dont les thèses "
            "anciennes et imprimées), des périodiques et des ressources électroniques ; il "
            "contient très peu d'articles. Une absence de résultat dans le Sudoc ne veut donc "
            "pas dire qu'un sujet n'a pas été étudié : complétez avec une base d'articles.\n"
            "Méthode conseillée : 1) count_records pour calibrer la requête (élargir si 0, "
            "affiner si des milliers) ; 2) search_sudoc pour lire les notices, page par page "
            "avec `start` ; 3) lookup_by_ppn pour la notice complète (résumé entier, notes) ; "
            "4) scan_index quand un nom de personne, de collectivité ou une vedette RAMEAU "
            "doit être écrit sous sa forme exacte ; 5) get_holdings pour savoir quelles "
            "bibliothèques possèdent un document. Écrire les termes sans accents. "
            "`sort=\"date_desc\"` donne les plus récents d'abord ; `group_editions=true` "
            "regroupe les éditions d'une même œuvre. "
            "Les notices de thèse donnent un NNT et un lien theses.fr ; les personnes et "
            "collectivités ont un PPN IdRef (`idref`)."
        ),
    )

    SERVER_NAME = "sudoc-sru"

    def _envelope(
        command: str,
        results: list[dict] | None = None,
        *,
        total_found: int | None = 0,
        error: str | None = None,
        **extra: Any,
    ) -> dict:
        """
        Construit l'enveloppe que renvoie chaque outil de ce serveur.

        `results` est toujours un tableau et `error` toujours présent (null en cas de
        succès) : un agent lit une défaillance amont dans la charge utile au lieu
        d'avoir à rattraper une erreur de protocole. Les champs annexes vides sont omis.
        """
        items = list(results or [])
        out: dict = {
            "source": SERVER_NAME,
            "command": command,
            "total_found": total_found,
            "returned": len(items),
            "results": items,
            "error": error,
        }
        out.update({k: v for k, v in extra.items() if v not in (None, "", [])})
        return out

    # ── Tool 1 : search ───────────────────────────────────────────────────────────

    @mcp.tool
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
        """
        Recherche des notices dans le catalogue Sudoc (livres, thèses, périodiques,
        ressources électroniques ; très peu d'articles).

        Chaque notice donne : ppn, url, doc_type, title, authors et contributors
        (avec leur fonction, ex. « directeur de thèse », et leur PPN IdRef), year,
        publisher, language, isbn, doi, nnt et theses_fr_url pour une thèse, thesis
        (type, discipline, établissement, année), abstract (tronqué à 600 caractères,
        texte complet avec lookup_by_ppn), subjects (RAMEAU), keywords, classification.
        Les champs vides sont omis. `next_start` donne la valeur de `start` pour la page
        suivante ; il est absent sur la dernière page.

        Syntaxe : `index=terme`, l'encodage SRU est fait par le serveur. Sans index, la
        requête est cherchée dans tous les mots (tou=). Opérateurs `and` (par défaut, ou
        une simple espace), `or` (ou `|`), `not`, tous de même priorité et appliqués de
        gauche à droite : parenthéser au besoin, ex. `(msu=bibliotheques or mti=bibliotheques)
        and msu=numerique`. Plusieurs mots après un index restent dans cet index :
        `mti=jardins japonais`. Troncature `*` en fin de mot : `mti=numeri*`. Expression
        exacte entre guillemets : `res="humanites numeriques"`. Écrire sans accents :
        le Sudoc trouve alors les formes accentuées et non accentuées.

        Index utiles pour une revue de littérature (type mot sauf mention) : tou (tous
        les mots), mti (mots du titre), res (résumé, sommaire), msu (sujets en français),
        msa (sujets en anglais), vma (vedette RAMEAU, phrase), aut (mots auteur), per
        (nom de personne, phrase : `per=eco,umberto` ou `per=eco*`), org (collectivité,
        phrase), nth (note de thèse : discipline, établissement, ex. `nth=sociologie and
        lyon`), edi (éditeur), col (collection), fgr (forme/genre, ex. `fgr=actes congres`),
        mee (MeSH anglais), fir (financement), rec (récompense). Identifiants : ppn, isb,
        isn, doi, nnt, ocn, num, sou. Exemplaires : rbc (RCR de bibliothèque), pcp, rpc,
        bqt, cot (cote, phrase). Un index phrase (tco, tab, per, org, vma, cot) compare
        à la vedette entière : écrire `vma="intelligence artificielle*"` (une valeur de
        plusieurs mots sans guillemets y est convertie) ou vérifier avec scan_index. Un terme égal à
        une clé d'index s'écrit entre guillemets : `mti="col" and galibier`.

        Args:
            query: Requête, ex. "mti=intelligence artificielle and msu=bibliotheques",
                "res=\\"science ouverte\\" or msu=science ouverte", "per=bourdieu,pierre".
            max_results: Notices par page, 1 à 50 (défaut 10).
            start: Rang de la première notice (1 = début ; reprendre `next_start`).
            doc_type: Type de document (limitation TDO). Code ou nom : y ou "these",
                b ou "livre", o ou "ebook", t ou "periodique", a ou "article", f, g, i,
                k, m, n, v, x.
            language: Langue du document, code ISO 639-2 à 3 lettres : fre, eng, ger,
                spa, ita, ara, jpn… (le serveur choisit l'index LAN ou LAI).
            country: Pays de publication, code ISO 3166 à 2 lettres : fr, de, us, jp…
                (le serveur choisit l'index PAY ou PAI).
            year_from: Année de publication minimale, incluse.
            year_to: Année de publication maximale, incluse (égale à year_from pour
                une seule année).
            sort: Ordre des résultats : "relevance" (pertinence), "date_desc" (plus
                récents d'abord), "date_asc", "title", "author". Sans valeur : ordre
                par défaut du catalogue.
            group_editions: true pour regrouper, dans la page, les notices d'une même
                œuvre (imprimé et électronique, rééditions) : la première reste, les
                autres sont listées dans son champ `other_editions`.
        """
        trace: list[dict] | None = [] if TRACE_DEFAULT else None
        full_query, err, notes = _build_query(
            query, doc_type=doc_type, language=language, country=country,
            year_from=year_from, year_to=year_to)
        if err:
            return _envelope("search_sudoc", error=err, query_used=query)
        sort = (sort or "").strip().lower() or None
        if sort and sort not in SORT_KEYS:
            return _envelope("search_sudoc", query_used=full_query, error=(
                f"sort inconnu : '{sort}'. Valeurs : {', '.join(SORT_KEYS)}."))
        size = max(1, min(int(max_results), MAX_PAGE))
        start = max(1, int(start))
        try:
            root = _get_xml(_search_url(full_query, start=start, maximum=size, sort=sort), trace)
        except SruError as e:
            return _envelope("search_sudoc", error=str(e), query_used=full_query, trace=trace)
        total = _total(root)
        records = _records(root)
        fetched = len(records)
        if group_editions and records:
            records = _group_editions(records)
            if len(records) < fetched:
                notes.append(f"{fetched - len(records)} notice(s) regroupée(s) avec une autre "
                             "édition de la même œuvre (champ other_editions).")
        hint = None
        if total == 0:
            hint = _zero_hint(query, _filtered(doc_type, language, country, year_from, year_to))
        elif not records and start > total:
            hint = f"start ({start}) dépasse le nombre de résultats ({total})."
        nxt = start + fetched
        return _envelope(
            "search_sudoc", records, total_found=total,
            query_used=full_query,
            next_start=nxt if fetched and nxt <= total else None,
            notes=notes, hint=hint, trace=trace,
        )

    # ── Tool 2 : lookup_by_ppn ────────────────────────────────────────────────────

    _PPN = re.compile(r"^\d{8}[\dXx]$")

    @mcp.tool
    def lookup_by_ppn(ppn: str | list[str]) -> dict:
        """
        Notice(s) Sudoc complète(s) à partir du PPN, l'identifiant de notice
        (https://www.sudoc.fr/<PPN>, champ `ppn` des résultats de search_sudoc).

        Rend tout ce que donne search_sudoc, sans troncature (résumé entier, tous les
        sujets), plus la description physique et les notes. Accepte jusqu'à 50 PPN en
        un appel, utile pour vérifier une bibliographie. Les PPN introuvables sont
        listés dans `not_found`.

        Args:
            ppn: Un PPN ("070685045") ou une liste de PPN. 9 caractères : 8 chiffres
                puis un chiffre ou X. Plusieurs PPN peuvent aussi être séparés par des
                virgules ou des espaces.
        """
        trace: list[dict] | None = [] if TRACE_DEFAULT else None
        raw = ppn if isinstance(ppn, list) else re.split(r"[\s,;]+", ppn or "")
        wanted = _dedupe([p.strip().upper() for p in raw if p and p.strip()])
        if not wanted:
            return _envelope("lookup_by_ppn", error="Aucun PPN fourni.")
        bad = [p for p in wanted if not _PPN.match(p)]
        if bad:
            return _envelope("lookup_by_ppn", error=(
                f"PPN invalide(s) : {', '.join(bad)}. Un PPN fait 9 caractères : 8 chiffres "
                "puis un chiffre ou X (ex. 070685045, 02750806X)."))
        if len(wanted) > MAX_PPN_BATCH:
            return _envelope("lookup_by_ppn",
                             error=f"{len(wanted)} PPN : {MAX_PPN_BATCH} au plus par appel.")
        query = " or ".join(f"ppn={p}" for p in wanted)
        try:
            root = _get_xml(_search_url(query, maximum=len(wanted)), trace)
        except SruError as e:
            return _envelope("lookup_by_ppn", error=str(e), trace=trace)
        found = {r.get("ppn", "").upper(): r for r in _records(root, full=True)}
        results = [found[p] for p in wanted if p in found]
        missing = [p for p in wanted if p not in found]
        return _envelope(
            "lookup_by_ppn", results, total_found=len(results),
            error=None if results else f"PPN introuvable(s) dans le Sudoc : {', '.join(missing)}",
            not_found=missing if results else None, trace=trace,
        )

    # ── Tool 3 : lookup_by_isbn ───────────────────────────────────────────────────

    def _isbn_variants(isbn: str) -> list[str] | None:
        """L'ISBN normalisé, plus sa forme ISBN-10 ↔ ISBN-13 quand elle existe."""
        s = re.sub(r"[\s-]", "", isbn).upper()
        if re.fullmatch(r"\d{9}[\dX]", s):
            core = "978" + s[:9]
            check = (10 - sum((3 if i % 2 else 1) * int(c) for i, c in enumerate(core)) % 10) % 10
            return [s, core + str(check)]
        if re.fullmatch(r"\d{13}", s):
            out = [s]
            if s.startswith("978"):
                core = s[3:12]
                check = (11 - sum((10 - i) * int(c) for i, c in enumerate(core)) % 11) % 11
                out.append(core + ("X" if check == 10 else str(check)))
            return out
        return None

    @mcp.tool
    def lookup_by_isbn(isbn: str) -> dict:
        """
        Notices Sudoc d'un ISBN (livres). Tirets et espaces sont ignorés, et l'ISBN est
        cherché sous ses deux formes (ISBN-10 et ISBN-13). Un même ISBN peut renvoyer
        plusieurs notices (éditions, réimpressions, version électronique). Pour un
        périodique, utiliser search_sudoc avec `isn=<ISSN>`.

        Args:
            isbn: ISBN-10 ou ISBN-13, ex. "978-2-07-036024-5" ou "2070360245".
        """
        trace: list[dict] | None = [] if TRACE_DEFAULT else None
        variants = _isbn_variants(isbn or "")
        if not variants:
            return _envelope("lookup_by_isbn", isbn_queried=isbn, error=(
                f"ISBN invalide : '{isbn}' (10 caractères dont un X final possible, ou 13 chiffres)."))
        query = " or ".join(f"isb={v}" for v in variants)
        try:
            root = _get_xml(_search_url(query, maximum=20), trace)
        except SruError as e:
            return _envelope("lookup_by_isbn", error=str(e), isbn_queried=isbn, trace=trace)
        records = _records(root)
        return _envelope(
            "lookup_by_isbn", records, total_found=_total(root),
            isbn_queried=isbn, query_used=query,
            error=None if records else f"Aucune notice Sudoc pour l'ISBN '{isbn}'.",
            trace=trace,
        )

    # ── Tool 4 : count_records ────────────────────────────────────────────────────

    @mcp.tool
    def count_records(
        query: str,
        doc_type: str | None = None,
        language: str | None = None,
        country: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> dict:
        """
        Nombre de notices qui répondent à une requête, sans les rapatrier : pour
        calibrer une requête avant search_sudoc (élargir si 0, affiner si des milliers),
        ou comparer des formulations et la répartition par période ou type de document.

        Même syntaxe et mêmes filtres que search_sudoc (voir sa description pour les
        index et les opérateurs).

        Args:
            query: Requête, ex. "msu=humanites numeriques".
            doc_type: Type de document, code TDO ou nom (y/"these", b/"livre"…).
            language: Code langue ISO 639-2 (fre, eng…).
            country: Code pays ISO 3166 (fr, de…).
            year_from: Année de publication minimale, incluse.
            year_to: Année de publication maximale, incluse.
        """
        trace: list[dict] | None = [] if TRACE_DEFAULT else None
        full_query, err, notes = _build_query(
            query, doc_type=doc_type, language=language, country=country,
            year_from=year_from, year_to=year_to)
        if err:
            return _envelope("count_records", total_found=None, error=err, query_used=query)
        try:
            root = _get_xml(_search_url(full_query, maximum=1), trace)
        except SruError as e:
            return _envelope("count_records", total_found=None, error=str(e),
                             query_used=full_query, trace=trace)
        total = _total(root)
        return _envelope(
            "count_records", total_found=total, query_used=full_query, notes=notes,
            hint=(_zero_hint(query, _filtered(doc_type, language, country, year_from, year_to))
                  if total == 0 else None),
            trace=trace,
        )

    # ── Tool 5 : get_holdings ─────────────────────────────────────────────────────

    MULTIWHERE_URL = "https://www.sudoc.fr/services/multiwhere/"
    HOLDINGS_CAP = 30   # bibliothèques détaillées par PPN

    def _as_list(x: Any) -> list:
        return x if isinstance(x, list) else ([] if x is None else [x])

    @mcp.tool
    def get_holdings(ppn: str | list[str]) -> dict:
        """
        Bibliothèques qui possèdent un document (localisations Sudoc), par PPN : nom
        court et numéro RCR de chaque bibliothèque, via le service multiwhere de l'Abes.
        Utile pour dire où consulter ou emprunter un ouvrage, ou mesurer sa diffusion
        (nombre de bibliothèques). Un RCR se réutilise dans search_sudoc avec l'index
        `rbc` (ex. `rbc=751052105 and msu=...`) pour se limiter au fonds d'une
        bibliothèque. Les ressources en ligne n'ont souvent pas de localisation.

        Args:
            ppn: Un PPN ou une liste de PPN (50 au plus), ex. "070685045".
        """
        trace: list[dict] | None = [] if TRACE_DEFAULT else None
        raw = ppn if isinstance(ppn, list) else re.split(r"[\s,;]+", ppn or "")
        wanted = _dedupe([p.strip().upper() for p in raw if p and p.strip()])
        bad = [p for p in wanted if not _PPN.match(p)]
        if not wanted or bad:
            return _envelope("get_holdings", error=(
                f"PPN invalide(s) : {', '.join(bad) or '(aucun)'}. Un PPN fait 9 caractères : "
                "8 chiffres puis un chiffre ou X."))
        if len(wanted) > MAX_PPN_BATCH:
            return _envelope("get_holdings", error=f"{len(wanted)} PPN : {MAX_PPN_BATCH} au plus par appel.")
        url = MULTIWHERE_URL + ",".join(wanted) + "&format=text/json"
        try:
            data = json.loads(_fetch(url, trace, service="Service multiwhere"))
        except SruError as e:
            return _envelope("get_holdings", error=str(e), trace=trace)
        except ValueError as e:
            return _envelope("get_holdings", error=f"Réponse multiwhere illisible : {e}", trace=trace)
        sudoc = (data.get("sudoc") or {}) if isinstance(data, dict) else {}
        by_ppn: dict[str, dict] = {}
        for q in _as_list(sudoc.get("query")):
            if not isinstance(q, dict):
                continue
            libs = _as_list((q.get("result") or {}).get("library"))
            libraries = [_compact({"rcr": lib.get("rcr"), "name": lib.get("shortname")})
                         for lib in libs if isinstance(lib, dict)]
            key = str(q.get("ppn") or "").upper()
            by_ppn[key] = _compact({
                "ppn": key, "libraries_count": len(libraries),
                "libraries": libraries[:HOLDINGS_CAP],
                "truncated": len(libraries) > HOLDINGS_CAP or None,
            })
        results = [by_ppn.get(p) or {"ppn": p, "libraries_count": 0} for p in wanted]
        found = [r for r in results if r["libraries_count"]]
        return _envelope(
            "get_holdings", results, total_found=len(found),
            error=None if found else "Aucune localisation pour ce(s) PPN (PPN inconnu, ou ressource "
                                     "sans exemplaire signalé, fréquent pour les ressources en ligne).",
            trace=trace,
        )

    # ── Tool 6 : scan_index ───────────────────────────────────────────────────────

    @mcp.tool
    def scan_index(
        index_key: str,
        term: str,
        maximum_terms: int = 25,
        response_position: int = 1,
    ) -> dict:
        """
        Parcourt un index du Sudoc dans l'ordre alphabétique à partir d'un terme
        (opération SRU `scan`) et donne, pour chaque forme indexée, son nombre de
        notices.

        Sert surtout aux index phrase (per, org, vma, tco, tab, cot), qui n'acceptent
        que la forme exacte du catalogue : scanner `per` avec "bourdieu" montre les
        formes "bourdieu,pierre…" à réutiliser telles quelles (`per=bourdieu,pierre`)
        ou tronquées (`per=bourdieu,p*`). Sert aussi à comprendre un zéro résultat (orthographe, variantes).
        Un seul index par appel, sans opérateur ni limitation.

        Args:
            index_key: Clé d'index, ex. "per", "org", "vma", "mti", "aut", "edi".
            term: Début du terme, sans accents, ex. "bourdieu", "eco,u", "bibliotheques numeriques".
            maximum_terms: Nombre de termes renvoyés, 1 à 100 (défaut 25).
            response_position: Rang de `term` dans la liste renvoyée (1 = en tête ;
                5 = quatre termes avant lui).
        """
        trace: list[dict] | None = [] if TRACE_DEFAULT else None
        key = (index_key or "").strip().lower()
        if key not in INDEXES:
            return _envelope("scan_index", index=index_key, start_term=term,
                             error=f"Index inconnu : '{index_key}'. Index valides : {', '.join(INDEXES)}.")
        if not (term or "").strip():
            return _envelope("scan_index", index=key, error="Terme de départ vide.")
        start = term.strip()
        if " " in start and not start.startswith('"'):
            # Sans guillemets, le scan part du premier mot seulement.
            start = f'"{start}"'
        n = max(1, min(int(maximum_terms), MAX_SCAN))
        pos = max(1, min(int(response_position), n))
        url = (f"{SRU_BASE_URL}?operation=scan&version=1.1"
               f"&scanClause={_encode(f'{key}={start}')}"
               f"&responsePosition={pos}&maximumTerms={n}")
        try:
            root = _get_xml(url, trace)
        except SruError as e:
            return _envelope("scan_index", error=str(e), index=key, start_term=term, trace=trace)

        terms: list[dict] = []
        for term_el in root.iter(f"{SRW}term"):
            # L'Abes laisse <srw:value> vide et place la forme indexée dans
            # <srw:displayTerm> : lire les deux.
            value = (term_el.findtext(f"{SRW}value") or "").strip()
            display = (term_el.findtext(f"{SRW}displayTerm") or "").strip()
            count = (term_el.findtext(f"{SRW}numberOfRecords") or "").strip()
            terms.append(_compact({"term": value or display or None,
                                   "count": int(count) if count.isdigit() else None}))
        return _envelope("scan_index", terms, total_found=len(terms),
                         index=key, start_term=term, trace=trace)

    # ══════════════════════════════════════════════════════════════════════════════
    # SECTION : entrypoint
    # ══════════════════════════════════════════════════════════════════════════════

    return mcp


@app.function(secrets=SECRETS)
@modal.concurrent(max_inputs=100)
@modal.asgi_app()
def web():
    """Web gateway for the MCP server."""
    from fastapi import FastAPI

    mcp = make_mcp_server()
    mcp_app = mcp.http_app(transport="streamable-http", stateless_http=True)

    # The MCP app owns a lifespan (session-manager startup); mounting it under a
    # FastAPI parent drops that lifespan unless it is handed over explicitly.
    fastapi_app = FastAPI(lifespan=mcp_app.router.lifespan_context)
    fastapi_app.mount("/", mcp_app, "mcp")

    return fastapi_app


@app.function(secrets=SECRETS)
async def test_tool(tool_name: str | None = None, arguments: str | None = None):
    """List the tools this deployment serves, and optionally call one.

        uvx modal run mcp/sudoc-sru/modal/mcp_server_stateless.py::test_tool

    Args:
        tool_name: Tool to call. Only the listing runs when omitted.
        arguments: JSON object of arguments for that tool. Defaults to `{}`.
    """
    import json

    from fastmcp import Client
    from fastmcp.client.transports import StreamableHttpTransport

    # `.aio()`: the blocking accessor warns when called from a coroutine.
    url = await web.get_web_url.aio()
    client = Client(StreamableHttpTransport(url=f"{url}/mcp/"))

    async with client:
        tools = await client.list_tools()
        for tool in tools:
            print(tool.name)

        if tool_name is None:
            return
        if tool_name not in {tool.name for tool in tools}:
            raise Exception(f"could not find tool {tool_name}")

        result = await client.call_tool(
            tool_name, json.loads(arguments) if arguments else {}
        )
        print(result.data)
