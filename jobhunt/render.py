"""Markdown -> LaTeX une page -> PDF (tectonic) ; Markdown -> HTML (aperçu) et DOCX (pandoc).
Sans tectonic, le PDF est imprimé depuis le HTML par Chrome."""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

CSS = """
@page { size: A4; margin: 14mm 16mm; }
body { font-family: -apple-system, "Helvetica Neue", Arial, sans-serif; font-size: 10.5pt;
       line-height: 1.38; color: #1d1d1f; max-width: none; margin: 0; padding: 0; }
h1 { font-size: 21pt; margin: 0 0 2px; letter-spacing: -0.3px; }
h1 + p { color: #555; margin: 0 0 10px; font-size: 9.5pt; }
h2 { font-size: 11.5pt; text-transform: uppercase; letter-spacing: 0.6px; color: #0b5cad;
     border-bottom: 1px solid #d0d7de; padding-bottom: 2px; margin: 14px 0 6px; }
h3 { font-size: 10.5pt; margin: 8px 0 2px; }
ul { margin: 2px 0 6px; padding-left: 18px; } li { margin: 1px 0; }
p { margin: 3px 0; } a { color: #0b5cad; text-decoration: none; }
"""


def md_to_pdf_docx(md_path: Path, max_level: int = 0) -> dict:
    """Génère .html, .docx, .tex et .pdf ; renvoie le résultat de mise en page
    {fits, pages, level, fill} (aussi écrit dans fit.json à côté du CV)."""
    html_path = md_path.with_suffix(".html")
    pdf_path = md_path.with_suffix(".pdf")
    docx_path = md_path.with_suffix(".docx")
    css_path = md_path.parent / "style.css"
    css_path.write_text(CSS)

    subprocess.run(["pandoc", str(md_path), "-s", "--embed-resources", "-c", str(css_path),
                    "--metadata", "title= ", "-o", str(html_path)], check=True)
    # pandoc ajoute un <header> vide pour le titre ; on le retire
    html = html_path.read_text()
    html = html.replace('<header id="title-block-header">\n<h1 class="title"> </h1>\n</header>', "")
    html_path.write_text(html)

    subprocess.run(["pandoc", str(md_path), "-o", str(docx_path)], check=True)
    css_path.unlink(missing_ok=True)
    from .latex import write_latex
    try:
        fit = write_latex(md_path, max_level)   # écrit aussi le PDF compilé depuis le LaTeX une page
    except Exception as e:                  # LaTeX en échec : on garde au moins le PDF Chrome
        fit = {"pdf": None, "fits": None, "pages": None, "level": None, "fill": None, "error": str(e)[:300]}
    if not fit.get("pdf"):
        subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-pdf-header-footer",
                        f"--print-to-pdf={pdf_path}", html_path.as_uri()],
                       check=True, capture_output=True, timeout=90)
    info = {k: fit.get(k) for k in ("fits", "pages", "level", "fill", "error")}
    (md_path.parent / "fit.json").write_text(json.dumps(info))
    return info
