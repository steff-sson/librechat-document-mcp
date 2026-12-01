"""Abnahme der Haus-CSS-Schicht: greift der verbindliche Look wirklich?"""

import json
import sys

import pymupdf

from tools import render_tools

failures = []


def check(name, ok, detail):
    print(f"{'OK  ' if ok else 'FAIL'} {name}: {detail}")
    if not ok:
        failures.append(name)


DOC = """<h1>Haus-CSS-Test</h1>
<p>Fliesstext mit <a href="https://www.gew.de/">Link</a>.</p>
<table>
  <tr><th>Kopf A</th><th>Kopf B</th></tr>
  <tr><td>Wert 1</td><td>Wert 2</td></tr>
</table>
<div class="page"></div>
<h1>Seite zwei</h1>
<pre>eine sehr lange Codezeile ohne Umbruchmoeglichkeit die niemals aus der Seite laufen darf</pre>
"""


def main() -> int:
    assert render_tools.HOUSE_CSS_NAME, "TOOLBOX_HOUSE_CSS ist leer - Schicht inaktiv"
    assert render_tools._house_css(), "Haus-CSS nicht lesbar"

    pdf, pages = render_tools.html_to_pdf(DOC)
    doc = pymupdf.open(stream=pdf, filetype="pdf")

    fonts, sizes, xs = set(), set(), []
    for page in doc:
        for block in page.get_text("dict")["blocks"]:
            for line in block.get("lines", []):
                for span in line["spans"]:
                    fonts.add(span["font"])
                    sizes.add(round(span["size"], 1))
                    xs.append(span["bbox"][0])

    check(
        "Carlito statt DejaVu",
        any("Carlito" in f for f in fonts),
        f"fonts={sorted(fonts)}",
    )
    check("11pt Grundschrift", 11.0 in sizes, f"sizes={sorted(sizes)}")
    check(
        "Rand 1.2cm aus Haus-CSS",
        abs(min(xs) - 1.2 / 2.54 * 72) <= 1.5,
        f"x0={min(xs):.2f}pt soll={1.2 / 2.54 * 72:.2f}pt",
    )

    red = [
        d for page in doc for d in page.get_drawings()
        if d.get("fill") and abs(d["fill"][0] - 0.890) < 0.02 and d["fill"][1] < 0.05
    ]
    check("GEW-Rot im Tabellenkopf", len(red) >= 1, f"{len(red)} rote Flaechen")

    text = "\n".join(p.get_text("text") for p in doc)
    check("Seitenzaehler", "1 / 2" in text and "2 / 2" in text, f"pages={pages}")

    page2 = doc[1].get_text("text") if pages > 1 else ""
    check("'.page' erzwingt Umbruch", "Seite zwei" in page2, f"pages={pages}")

    overflow = [
        s["bbox"][2] for page in doc for b in page.get_text("dict")["blocks"]
        for l in b.get("lines", []) for s in l["spans"]
        if s["bbox"][2] > doc[0].rect.width
    ]
    check("kein Ueberlauf aus der Seite", not overflow, f"{len(overflow)} Spans ausserhalb")

    doc.close()

    # Opt-Out muss die Haus-Schicht wirklich abschalten
    plain_pdf, _ = render_tools.html_to_pdf(DOC, style="plain")
    plain_doc = pymupdf.open(stream=plain_pdf, filetype="pdf")
    plain_fonts = {
        s["font"]
        for b in plain_doc[0].get_text("dict")["blocks"]
        for l in b.get("lines", [])
        for s in l["spans"]
    }
    plain_doc.close()
    check(
        "style=plain schaltet Haus-Look ab",
        not any("Carlito" in f for f in plain_fonts),
        f"fonts={sorted(plain_fonts)}",
    )

    print(json.dumps({"ok": not failures, "fehler": failures}, ensure_ascii=False))
    return 0 if not failures else 1


if __name__ == "__main__":
    sys.exit(main())
