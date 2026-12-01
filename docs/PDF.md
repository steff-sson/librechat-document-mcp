# PDF-Erzeugung: Renderer, Gestaltung, Grenzen

Diese Datei beschreibt, wie die Toolbox PDFs erzeugt, warum es so gebaut ist und
welche Stolperfallen beim Ändern lauern. Sie ergänzt
[`INSTALL.md`](INSTALL.md) (Betrieb) und [`SECURITY.md`](SECURITY.md) (Risiken).

---

## Warum nicht Markdown

Markdown kann Zeilenlinien, Seitenumbrüche, Schriftgrößen und Ränder strukturell
nicht ausdrücken. Ein Schema-Fix löst das nicht – es fehlte der Renderer. Deshalb
ist **HTML/CSS die Eingabe** und **WeasyPrint** die Layout-Engine.

```
Markdown ──pandoc──▶ HTML ──┐
                            ├──▶ WeasyPrint ──▶ PDF
HTML (direkt) ──────────────┘
```

`md_to_pdf` und `html_to_pdf` teilen sich denselben Renderer; Markdown ist nur
eine bequemere Eingabe.

**Früher:** pandoc → DOCX → LibreOffice. Dabei gingen Tabellenstruktur,
Zeilenlinien und jedes CSS verloren – HTML-Tabellen wurden zu Fließtext.
LibreOffice bleibt nur noch für `docx_to_pdf` im Image.

---

## CSS-Rangfolge über Origins

Vier Stufen, niedrigste zuerst:

| Stufe | Inhalt | Ort |
|---|---|---|
| 1 | `assets/print-base.css` – technische Grundlage (Margin-Reset, Tabellen, keine Silbentrennung) | User-Origin |
| 2 | `assets/print-gew.css` – verbindlicher Haus-Look | User-Origin |
| 3 | `@page`/`font-size` aus den Tool-Parametern | Autor-Origin |
| 4 | `css=` oder `css_file=` des Aufrufers | Autor-Origin |

**Warum diese Trennung:** Stufe 1 und 2 gehen als eigene Stylesheets über
`HTML.render(stylesheets=[...])`, also in den **User-Origin**. Stufe 3 und 4
stehen als `<style>` im Dokument, also im **Autor-Origin**. Autor schlägt User
**unabhängig von der Spezifität**.

Das ist der entscheidende Punkt: `tr { border-bottom: 0.5pt }` aus dem Aufrufer
gewinnt gegen `table tr { border-top: 1px }` aus dem Haus-CSS, obwohl Letzteres
spezifischer ist. Innerhalb eines Origins wäre das nicht möglich.

> **Nicht auf `@layer` umstellen.** WeasyPrint < 67 verwirft `@layer` samt Inhalt
> (`WARNING: Unknown rule <AtRule @layer …>`). Das äußert sich heimtückisch: der
> UA-`body`-Margin kommt zurück (Text 6 pt neben dem Rand), und der ganze
> Haus-Look verschwindet. Ab 67 funktioniert `@layer`, aber die Origin-Trennung
> ist versionsunabhängig und bleibt die robustere Wahl.

---

## Parameter

`html_to_pdf(html, filename, css, css_file, page_size, margin, font_size,
landscape, base_url, title, style)`

`md_to_pdf(markdown, filename, title, css, css_file, page_size, margin,
font_size, landscape, style)`

| Parameter | Wirkung |
|---|---|
| `page_size` | `A4 \| A3 \| A5 \| Letter \| Legal \| "210mm 297mm"`, auch `"A4 landscape"` |
| `margin` | CSS-Shorthand mit 1–4 Längen: `"15mm"`, `"10mm 15mm"` |
| `font_size` | Grundschrift des Textkörpers, z. B. `"9pt"`, `"0.95rem"` |
| `css` / `css_file` | eigene Gestaltung; `css_file` nimmt Dateiname oder UUID einer im Chat hochgeladenen Datei |
| `style` | `"haus"` (Standard) oder `"plain"` – siehe unten |
| `base_url` | Basis für relative Pfade; nur freigegebene Hosts |

**Wichtig:** `margin`, `font_size` und `page_size` werden **nur gesetzt, wenn sie
ausdrücklich angegeben sind**. Ohne Angabe entscheidet das Stylesheet. Sonst
würde ein Parameter-`@page` die Gestaltung überschreiben, die im CSS definiert
ist.

### `style="plain"`

Schaltet Stufe 2 ab, Stufe 1 bleibt. Nötig, wenn eigenes CSS die Tabellenrahmen
vollständig selbst bestimmt: der Haus-Look setzt `table td { border: 1px }`, und
bei `border-collapse: collapse` löst der Browser den Konflikt zugunsten der
breiteren Grenze auf. Eine `0.5pt`-Zeilenlinie verschwindet dann – korrektes
CSS-Verhalten, aber nicht das, was man erwartet.

---

## Haus-Look anpassen

`assets/print-gew.css` ist die eine Quelle für beide Welten (VSCodium-Ablauf und
LibreChat). Änderungen dort wirken nach einem Rebuild.

Drei Anpassungen gegenüber dem VSCodium-Original, im Dateikopf dokumentiert:

1. **Carlito** in den Font-Stacks – Calibri existiert auf dem Server nicht.
   Zusätzlich ein fontconfig-Alias in `assets/local.conf`, damit fremdes CSS mit
   `font-family: Calibri` ebenfalls richtig sitzt. Carlito ist metrisch identisch.
2. **Seitenzähler** über `@page { @bottom-right { content: counter(page) " / "
   counter(pages) } }`. Die Klassen `.pageNumber` / `.totalPages` haben in
   WeasyPrint keine Entsprechung.
3. **`pre { white-space: pre-wrap }`** statt `overflow-x: auto`, das WeasyPrint
   ignoriert – sonst laufen lange Codezeilen aus der Seite.

Haus-Look global abschalten: `TOOLBOX_HOUSE_CSS` leeren.

---

## Grenzen

- **Kein Internet.** Der Container hängt in `net_tools` (`internal: true`).
  Externe Bilder und `@import`-URLs werden vom `url_fetcher` blockiert – sonst
  wäre das HTML aus dem Chat ein Sprungbrett ins interne Netz. Bilder als
  `data:`-URI einbetten. Einzelne Hosts über `TOOLBOX_ASSET_HOSTS` freigeben
  (Komma-Liste, prüft nur den Hostnamen).
- **Kein JavaScript.** Seiten, die Inhalte per Script aufbauen, bleiben leer.
- **Flexbox und Grid** funktionieren nur in einfachen Fällen; `position: sticky`
  und `@media screen` gibt es nicht (`@media print` greift).
- **`!important`-Verbot:** Basis- und Haus-Sheet dürfen kein `!important`
  enthalten. Ein `!important` im User-Origin ist für Aufrufer-CSS unschlagbar,
  weil User-`!important` über Autor-`!important` steht.
- **Größen- und Zeitlimits:** HTML ≤ 2 MB (`TOOLBOX_MAX_HTML_BYTES`), Rendern
  bricht nach `TOOLBOX_RENDER_TIMEOUT` ab. WeasyPrint selbst kennt kein Timeout,
  deshalb läuft der Aufruf in einem Thread mit Zeitlimit.

---

## Umgebungsvariablen

| Variable | Standard | Zweck |
|---|---|---|
| `TOOLBOX_HOUSE_CSS` | `print-gew.css` | Dateiname im `assets/`-Verzeichnis; leer = Haus-Look aus |
| `TOOLBOX_ASSETS` | `<install>/assets` | abweichender Pfad für Stylesheets |
| `TOOLBOX_ASSET_HOSTS` | – | erlaubte Hosts für `base_url` und externe Assets |
| `TOOLBOX_MAX_HTML_BYTES` | `2097152` | Obergrenze für die HTML-Eingabe |
| `TOOLBOX_RENDER_TIMEOUT` | `TOOLBOX_CONVERT_TIMEOUT` | Zeitlimit für einen Render |
| `TOOLBOX_CONVERT_TIMEOUT` | `60` | Zeitlimit für pandoc/soffice |

---

## Prüfen statt ansehen

`pdf_links` liefert Seite, URI und Rect jeder Link-Annotation; `pdf_read` nennt
die Linkanzahl pro Seite. Damit ist Klickbarkeit deterministisch nachweisbar.

Zwei Testreihen, beide laufen im Container:

```bash
docker exec -i -e PYTHONPATH=/opt/toolbox toolbox python3 /dev/stdin \
  < tests/acceptance_pdf.py          # Engine: die sechs Abnahmekriterien
docker exec -i -e PYTHONPATH=/opt/toolbox toolbox python3 /dev/stdin \
  < tests/acceptance_house_css.py    # Haus-Look und style=plain
```

> **Immer `-i` mitgeben.** Ohne stdin-Attach liest `python3 /dev/stdin` ein
> leeres Skript und endet still mit Exit-Code 0 – der Test sieht dann bestanden
> aus, ohne zu laufen.

Was `acceptance_pdf.py` misst (Engine-Fähigkeiten, bewusst ohne Haus-Schicht):

| Kriterium | Messung |
|---|---|
| `font-size: 9pt` | `span["size"]` im Textlayer |
| Rand 15 mm | kleinste Textkoordinate ≈ 42,52 pt |
| `tr`-Zeilenlinie 0,5 pt | Breite der Strichstärke in `page.get_drawings()` |
| `page-break-after` | Seitenzahl und Inhalt der Folgeseite |
| `<a href>` klickbar | `page.get_links()` liefert die URI |
| kein Wortbruch | langes Wort unzerteilt, keine Trennung am Zeilenende |

---

## Deployment

```bash
cd ~/docker
docker compose build toolbox
docker compose up -d --no-deps toolbox
```

**Immer aus `~/docker`.** Die Wurzel-Compose bindet `LibreChat/docker-compose.yaml`
per `include:` ein; nur so stimmt der Projektname (`docker`) und damit das
Image-Tag `docker-toolbox`. Ein Build aus `LibreChat/` heraus taggt
`librechat-toolbox` – der Container läuft dann unbemerkt auf dem alten Image.
