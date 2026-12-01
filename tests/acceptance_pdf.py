"""Abnahmetests fuer html_to_pdf / md_to_pdf / pdf_links / text_write.

Laeuft im Container:  python3 tests/acceptance_pdf.py
Misst die sechs Kriterien am erzeugten PDF, statt sie zu behaupten.
"""

import io
import json
import sys

import pymupdf

from tools import pdf_tools, render_tools

# Dies ist ein ENGINE-Test: er prueft, was WeasyPrint selbst kann. Der Haus-Look
# wuerde mit "table td { border: 1px }" die 0.5pt-Zeilenlinien ueber die
# border-collapse-Aufloesung verdraengen. Deshalb hier bewusst ohne Haus-Schicht.
render_tools._house_css = lambda: ""

MM = 72 / 25.4

CSS = """
h1 { font-size: 14pt; margin: 0 0 3mm; }
table { width: 100%; border-collapse: collapse; table-layout: fixed; }
th, td { padding: 1mm 1.5mm; vertical-align: top; }
.c-rank { width: 6%; }
.c-title { width: 64%; }
.c-pv { width: 15%; text-align: right; }
tr { border-bottom: 0.5pt solid #999999; }
.t1 { page-break-after: always; }
"""

DOC = """<h1>Kriterien-Test</h1>
<p>Fliesstext in neun Punkt mit <a href="https://www.gew.de/">einem Link zur GEW</a>.</p>
<table class="t1">
  <thead><tr><th class="c-rank">#</th><th class="c-title">Beitrag</th><th class="c-pv">Aufrufe</th></tr></thead>
  <tbody>
    <tr><td>1</td><td>Donaudampfschifffahrtsgesellschaftskapitaenswitwe</td><td>12.480</td></tr>
    <tr><td>2</td><td>Zweiter Eintrag</td><td>931</td></tr>
  </tbody>
</table>
<table>
  <thead><tr><th class="c-rank">#</th><th class="c-title">Zweite Tabelle</th><th class="c-pv">Aufrufe</th></tr></thead>
  <tbody><tr><td>1</td><td>Beginnt auf Seite 2</td><td>5</td></tr></tbody>
</table>
"""

LONGWORD = "Donaudampfschifffahrtsgesellschaftskapitaenswitwe"

failures = []
checks = []


def check(name, ok, detail):
    checks.append({"kriterium": name, "ok": bool(ok), "messwert": detail})
    if not ok:
        failures.append(f"{name}: {detail}")


def main() -> int:
    pdf, pages = render_tools.html_to_pdf(
        DOC, css=CSS, page_size="A4", margin="15mm", font_size="9pt"
    )
    doc = pymupdf.open(stream=pdf, filetype="pdf")

    sizes, xs, ys = set(), [], []
    for page in doc:
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    sizes.add(round(span["size"], 2))
                    xs.append(span["bbox"][0])
                    ys.append(span["bbox"][1])

    # 1 Schriftgroesse messbar
    check("1 font-size 9pt", 9.0 in sizes, f"Schriftgroessen={sorted(sizes)}")

    # 2 Rand <= 15mm
    check(
        "2 Rand 15mm",
        abs(min(xs) - 15 * MM) <= 1.5 and abs(min(ys) - 15 * MM) <= 6,
        f"x0={min(xs):.2f}pt y0={min(ys):.2f}pt soll={15 * MM:.2f}pt",
    )

    # 3 Zeilenlinie 0,5pt aus tr border-bottom
    rules = []
    for page in doc:
        for d in page.get_drawings():
            r = d["rect"]
            if r.width >= 50 and r.height <= 2.5:
                rules.append((page.number + 1, round(r.y0, 1), round(d.get("width") or 0, 3)))
    half = [r for r in rules if abs(r[2] - 0.5) < 0.06]
    check(
        "3 tr-Rahmen 0.5pt",
        len(half) >= 3,
        f"{len(half)} Linien mit 0.5pt (von {len(rules)} horizontalen Linien)",
    )

    # 4 page-break-after -> Folgetabelle auf Seite 2
    page2 = doc[1].get_text("text") if doc.page_count > 1 else ""
    check(
        "4 page-break-after",
        pages == 2 and "Zweite Tabelle" in page2,
        f"pages={pages} tabellenkopf_auf_seite2={'Zweite Tabelle' in page2}",
    )

    # 5 <a href> -> Link-Annotation
    uris = [l["uri"] for page in doc for l in page.get_links() if l.get("uri")]
    check("5 Link-Annotation", "https://www.gew.de/" in uris, f"uris={uris}")

    # 6 kein Wortbruch bei table-layout fixed
    text = "".join(p.get_text("text") for p in doc).replace("\n", "")
    intact = LONGWORD in text
    hyphenated = "Donaudampfschifffahrts-" in text
    in_column = all(
        span["bbox"][2] <= max(xs) + 600 for page in doc
        for block in page.get_text("dict")["blocks"]
        for line in block.get("lines", [])
        for span in line["spans"]
    )
    check(
        "6 kein Wortbruch",
        intact and not hyphenated and in_column,
        f"wort_vollstaendig={intact} getrennt={hyphenated}",
    )

    doc.close()

    # pdf_links muss dieselbe Annotation finden
    links = pdf_tools._pdf_links(pdf)
    check(
        "7 pdf_links findet URI",
        links["count"] == 1 and links["links"][0].get("uri") == "https://www.gew.de/",
        json.dumps(links, ensure_ascii=False)[:160],
    )

    # 8 pdf_read zaehlt Links pro Seite
    read = pdf_tools._read_pdf(pdf, "1")
    check("8 pdf_read links", read["pages"][0]["links"] == 1, f"seite1_links={read['pages'][0]['links']}")

    # 9 Markdown mit eigener CSS-Klasse und Rahmendefinition
    md = (
        "# MD-Test\n\n| # | Beitrag |\n|---|---|\n| 1 | Erste Zeile |\n| 2 | Zweite Zeile |\n\n"
        "<p>Rohes HTML bleibt erhalten: <a href=\"https://www.gew.de/\">Link</a></p>\n"
    )
    md_pdf, md_pages = pdf_tools._md_to_pdf(
        md,
        title="MD",
        css="table { border-collapse: collapse } td { border-bottom: 0.5pt solid #999 }",
        font_size="9pt",
        margin="10mm",
    )
    md_doc = pymupdf.open(stream=md_pdf, filetype="pdf")
    md_text = md_doc[0].get_text("text")
    md_rules = [
        d for page in md_doc for d in page.get_drawings()
        if d["rect"].width >= 50 and d["rect"].height <= 2.5 and abs((d.get("width") or 0) - 0.5) < 0.06
    ]
    md_links = [l for l in md_doc[0].get_links() if l.get("uri")]
    md_sizes = {
        round(s["size"], 1)
        for b in md_doc[0].get_text("dict")["blocks"]
        for l in b.get("lines", [])
        for s in l["spans"]
    }
    md_doc.close()
    check(
        "9 Markdown + custom.css",
        "Erste Zeile" in md_text and len(md_rules) >= 2 and md_links and 9.0 in md_sizes,
        f"zeilen={len(md_rules)} links={len(md_links)} groessen={sorted(md_sizes)} pages={md_pages}",
    )

    print(json.dumps({"checks": checks, "ok": not failures}, indent=2, ensure_ascii=False))
    if failures:
        print("\nFEHLGESCHLAGEN:\n- " + "\n- ".join(failures))
        return 1
    print("\nAlle Abnahmekriterien erfuellt.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
