"""HTML -> PDF mit WeasyPrint. Echte Layout-Engine statt Markdown-Umweg.

Markdown kann Zeilenlinien, Seitenumbrueche, Schriftgroessen und Raender
strukturell nicht ausdruecken. Deshalb ist HTML/CSS die Eingabe, und WeasyPrint
uebernimmt Satz und Paginierung.

Kette:  HTML + CSS-Schichten  ->  WeasyPrint  ->  PDF
        Markdown -> pandoc -> HTML -> (siehe oben)
"""

import html as html_mod
import logging
import os
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FuturesTimeout
from urllib.parse import urlparse

log = logging.getLogger("toolbox.render")

CONVERT_TIMEOUT = int(os.environ.get("TOOLBOX_CONVERT_TIMEOUT", "60"))
RENDER_TIMEOUT = int(os.environ.get("TOOLBOX_RENDER_TIMEOUT", str(CONVERT_TIMEOUT)))
MAX_HTML_BYTES = int(os.environ.get("TOOLBOX_MAX_HTML_BYTES", str(2 * 1024 * 1024)))

_HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ASSETS_DIR = os.environ.get("TOOLBOX_ASSETS", os.path.join(_HERE, "assets"))
BASE_CSS_PATH = os.path.join(ASSETS_DIR, "print-base.css")

# Haus-CSS: der verbindliche Look. Leerer Wert schaltet die Schicht ab.
HOUSE_CSS_NAME = os.environ.get("TOOLBOX_HOUSE_CSS", "print-gew.css").strip()
HOUSE_CSS_PATH = os.path.join(ASSETS_DIR, HOUSE_CSS_NAME) if HOUSE_CSS_NAME else ""

# Ohne Eintrag hier laedt WeasyPrint KEINE externen Ressourcen. Die Toolbox
# haengt in einem internen Netz; ungefiltertes Nachladen waere ein SSRF-Weg
# in alles, was von dort erreichbar ist.
ASSET_HOSTS = {
    h.strip().lower()
    for h in os.environ.get("TOOLBOX_ASSET_HOSTS", "").split(",")
    if h.strip()
}

NAMED_PAGE_SIZES = {
    "a3": "A3",
    "a4": "A4",
    "a5": "A5",
    "letter": "Letter",
    "legal": "Legal",
    "tabloid": "Tabloid",
}

_LENGTH = r"\d+(?:\.\d+)?(?:mm|cm|pt|in|px)"
_SIZE_PAIR = re.compile(_LENGTH + r"\s+" + _LENGTH)

MD_READER = (
    "markdown+raw_html+pipe_tables+footnotes+strikeout+task_lists"
    "+definition_lists+smart"
)


class ToolError(Exception):
    """Fehler, den das Modell lesen und korrigieren kann."""


# --------------------------------------------------------------------------
# CSS-Schichten
# --------------------------------------------------------------------------


def _base_css() -> str:
    """Grundlage aus assets/print-base.css. Fehlt sie, wird das gemeldet."""
    try:
        with open(BASE_CSS_PATH, encoding="utf-8") as fh:
            return fh.read()
    except OSError as exc:
        raise ToolError(f"Basis-Stylesheet fehlt ({BASE_CSS_PATH}): {exc}")


def normalize_style(style: str | None) -> bool:
    """True = Haus-Look an, False = nur technische Grundlage."""
    value = (style or "haus").strip().lower()
    if value in ("haus", "house", "default", "standard"):
        return True
    if value in ("plain", "none", "off", "basis"):
        return False
    raise ToolError(
        f"style '{style}' ist ungueltig. Erlaubt: 'haus' (Standard) oder 'plain'."
    )


def _house_css() -> str:
    """Haus-CSS. Fehlt die Datei, wird ohne sie weitergearbeitet (mit Warnung)."""
    if not HOUSE_CSS_PATH:
        return ""
    try:
        with open(HOUSE_CSS_PATH, encoding="utf-8") as fh:
            return fh.read()
    except OSError:
        log.warning("Haus-CSS nicht lesbar: %s", HOUSE_CSS_PATH)
        return ""


def normalize_page_size(page_size: str | None, landscape: bool = False) -> str:
    """'a4' | 'A4 landscape' | '210mm 297mm' -> gueltiger CSS-size-Wert."""
    raw = (page_size or "A4").strip()
    low = raw.lower()
    if low.endswith(" landscape"):
        landscape = True
        low = low[: -len(" landscape")].strip()
    elif low.endswith(" portrait"):
        landscape = False
        low = low[: -len(" portrait")].strip()

    if low in NAMED_PAGE_SIZES:
        size = NAMED_PAGE_SIZES[low]
    elif _SIZE_PAIR.fullmatch(low):
        size = low
    else:
        raise ToolError(
            f"page_size '{raw}' ist ungueltig. Erlaubt: "
            f"{', '.join(sorted(v for v in NAMED_PAGE_SIZES.values()))} "
            "oder zwei Laengen wie '210mm 297mm'."
        )
    return f"{size} landscape" if landscape else size


def normalize_margin(margin: str | None) -> str:
    """CSS-Shorthand mit 1-4 Laengen. Leer -> 15mm."""
    if margin is None or not str(margin).strip():
        return "15mm"
    parts = str(margin).split()
    ok = 1 <= len(parts) <= 4 and all(
        p == "0" or re.fullmatch(_LENGTH, p) for p in parts
    )
    if not ok:
        raise ToolError(
            f"margin '{margin}' ist ungueltig. Erlaubt sind 1-4 Laengen, "
            "z. B. '15mm' oder '10mm 15mm'."
        )
    return " ".join(parts)


def _normalize_font_size(font_size: str | None) -> str | None:
    if not font_size:
        return None
    value = str(font_size).strip()
    if not re.fullmatch(r"\d+(?:\.\d+)?(?:pt|px|mm|cm|em|rem|%)", value):
        raise ToolError(
            f"font_size '{font_size}' ist ungueltig. Beispiele: '9pt', '11pt', '0.95rem'."
        )
    return value


def _page_css(
    page_size: str | None, margin: str | None, font_size: str | None, landscape: bool
) -> str:
    """Nur setzen, was ausdruecklich gewuenscht ist.

    Alles andere bleibt dem Haus-CSS ueberlassen. Sonst wuerde ein Parameter-
    @page die Gestaltung ueberschreiben, die im Stylesheet definiert ist.
    """
    decls = []
    if page_size:
        decls.append(f"size: {page_size}{' landscape' if landscape else ''}")
    if margin:
        decls.append(f"margin: {margin}")
    rules = []
    if decls:
        rules.append("@page { " + "; ".join(decls) + "; }")
    if font_size:
        rules.append(f"body {{ font-size: {font_size}; }}")
    return "\n".join(rules)


# --------------------------------------------------------------------------
# Dokumentaufbau
# --------------------------------------------------------------------------


def _wrap_fragment(html: str) -> str:
    return (
        '<!DOCTYPE html><html lang="de"><head><meta charset="utf-8">'
        "</head><body>" + html + "</body></html>"
    )


def build_document(
    html: str,
    title: str | None = None,
    head_css: str = "",
    tail_css: str = "",
) -> str:
    """Vollstaendiges HTML mit geschichteter CSS-Einbettung.

    head_css steht am Anfang von <head> (Basis + Parameter), tail_css am Ende
    (custom.css). Damit gewinnt custom.css gegen alles ausser Inline-Styles.
    """
    doc = html if re.search(r"<html[\s>]", html, re.I) else _wrap_fragment(html)

    if title and not re.search(r"<title[\s>]", doc, re.I):
        title_tag = f"<title>{html_mod.escape(title)}</title>"
    else:
        title_tag = ""

    head_start = ""
    if head_css:
        head_start += f"<style>\n{head_css}\n</style>\n"
    head_start += title_tag

    head_end = f"\n<style>\n{tail_css}\n</style>\n" if tail_css else ""

    if re.search(r"</head\s*>", doc, re.I):
        if head_start:
            doc = re.sub(
                r"(<head[^>]*>)",
                lambda m: m.group(1) + "\n" + head_start,
                doc,
                count=1,
                flags=re.I,
            )
        if head_end:
            doc = re.sub(
                r"</head\s*>", head_end + "</head>", doc, count=1, flags=re.I
            )
        return doc

    # Fragment ohne <head>: einen anlegen
    return re.sub(
        r"(<html[^>]*>)",
        lambda m: m.group(1) + "<head>" + head_start + "</head>",
        doc,
        count=1,
        flags=re.I,
    )


def _guard_fetcher(url, *args, **kwargs):
    """Erlaubt data:-URIs und ausdruecklich freigegebene Hosts. Sonst nichts."""
    from weasyprint import default_url_fetcher

    parsed = urlparse(url)
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()

    if scheme == "data":
        return default_url_fetcher(url, *args, **kwargs)
    if scheme in ("http", "https") and host in ASSET_HOSTS:
        return default_url_fetcher(url, *args, **kwargs)

    log.warning("Asset blockiert: %s", url[:120])
    raise ToolError(
        f"Externe Ressource blockiert: {url[:80]}. Die Toolbox hat kein "
        "Internet; Bilder muessen als data:-URI inline stehen."
    )


def _check_base_url(base_url: str | None) -> str | None:
    if not base_url:
        return None
    scheme = urlparse(base_url).scheme.lower()
    if scheme not in ("http", "https"):
        raise ToolError(
            f"base_url '{base_url}' ist ungueltig: nur http/https erlaubt."
        )
    host = (urlparse(base_url).hostname or "").lower()
    if host not in ASSET_HOSTS:
        raise ToolError(
            f"base_url-Host '{host}' ist nicht freigegeben. Freigabe ueber "
            "TOOLBOX_ASSET_HOSTS."
        )
    return base_url


def _render(
    pdf_html: str, base_url: str | None, user_sheets: list[str] | None = None
) -> tuple[bytes, int]:
    """Rendert im Thread mit Zeitlimit. WeasyPrint selbst kennt kein Timeout.

    user_sheets landen im User-Origin und verlieren gegen jedes Autor-CSS aus
    dem Dokument - genau die gewuenschte Rangfolge.
    """

    def work():
        from weasyprint import CSS, HTML

        sheets = [CSS(string=sheet) for sheet in (user_sheets or []) if sheet]
        document = HTML(
            string=pdf_html, base_url=base_url, url_fetcher=_guard_fetcher
        ).render(stylesheets=sheets)
        data = document.write_pdf()
        return data, len(document.pages)

    executor = ThreadPoolExecutor(max_workers=1)
    try:
        future = executor.submit(work)
        return future.result(timeout=RENDER_TIMEOUT)
    except FuturesTimeout:
        raise ToolError(
            f"PDF-Erzeugung: Zeitlimit von {RENDER_TIMEOUT}s ueberschritten. "
            "Dokument verkleinern."
        )
    finally:
        executor.shutdown(wait=False)


def html_to_pdf(
    html: str,
    css: str | None = None,
    css_file_css: str | None = None,
    page_size: str = "A4",
    margin: str | None = None,
    font_size: str | None = None,
    landscape: bool = False,
    base_url: str | None = None,
    title: str | None = None,
    style: str = "haus",
) -> tuple[bytes, int]:
    """HTML + CSS -> (PDF-Bytes, Seitenzahl)."""
    if not html or not html.strip():
        raise ToolError("html ist leer.")

    size_value = None
    if page_size and str(page_size).strip():
        size = normalize_page_size(page_size, landscape)
        landscape = "landscape" in size
        size_value = size.replace(" landscape", "")
    elif landscape:
        size_value = "A4"

    marg = (
        normalize_margin(margin)
        if margin is not None and str(margin).strip()
        else None
    )
    font = _normalize_font_size(font_size)

    # Rangfolge ueber CSS-Origins, nicht ueber Cascade Layers: WeasyPrint < 67
    # verwirft @layer stillschweigend ("Unknown rule"). Base und Haus-CSS gehen
    # als User-Stylesheets mit, Parameter- und Aufrufer-CSS als Autor-<style> im
    # Dokument. Autor schlaegt User unabhaengig von der Spezifitaet - damit
    # gewinnt "tr { border-bottom: 0.5pt }" gegen "table tr { border-top }"
    # aus dem Haus-CSS.
    head_css = _page_css(size_value, marg, font, landscape)
    tail_css = "\n".join(p for p in (css_file_css, css) if p and p.strip())

    doc = build_document(html, title=title, head_css=head_css, tail_css=tail_css)

    if len(doc.encode("utf-8")) > MAX_HTML_BYTES:
        raise ToolError(
            f"HTML ist groesser als {MAX_HTML_BYTES // 1024} KB. "
            "Inhalt aufteilen oder Bilder verkleinern."
        )
    house = _house_css() if normalize_style(style) else ""
    user_sheets = [sheet for sheet in (_base_css(), house) if sheet]
    return _render(doc, _check_base_url(base_url), user_sheets)


# --------------------------------------------------------------------------
# Markdown -> HTML (pandoc, damit Tabellen und rohes HTML erhalten bleiben)
# --------------------------------------------------------------------------


def markdown_to_html(markdown: str) -> str:
    """Markdown -> HTML5-Fragment. raw_html bleibt erhalten (Tabellen, divs)."""
    try:
        proc = subprocess.run(
            ["pandoc", "--from", MD_READER, "--to", "html5", "--wrap=none"],
            input=markdown.encode("utf-8"),
            capture_output=True,
            timeout=CONVERT_TIMEOUT,
            start_new_session=True,
        )
    except subprocess.TimeoutExpired:
        raise ToolError(f"Markdown-Umwandlung: Zeitlimit von {CONVERT_TIMEOUT}s")
    if proc.returncode != 0:
        raise ToolError(
            "Markdown -> HTML fehlgeschlagen: "
            + (proc.stderr or b"").decode("utf-8", "replace")[:300]
        )
    return proc.stdout.decode("utf-8", "replace")


def markdown_to_pdf(
    markdown: str,
    title: str | None = None,
    **kwargs,
) -> tuple[bytes, int]:
    """Markdown -> HTML -> PDF. kwargs gehen an html_to_pdf."""
    if not markdown or not markdown.strip():
        raise ToolError("markdown ist leer.")
    return html_to_pdf(markdown_to_html(markdown), title=title, **kwargs)
