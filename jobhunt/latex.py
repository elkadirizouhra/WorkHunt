"""CV Markdown -> LaTeX (même mise en page que le CV d'origine), compilable sur Overleaf (pdfLaTeX).

Conversion déterministe (pandoc + post-traitement) : aucune IA ici, donc rien ne peut être
ajouté ou modifié dans le contenu. Pandoc s'occupe de l'échappement (&, %, _, #, $...).
"""
from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from pathlib import Path

# Niveau 0 = style EXACT du CV d'origine de l'utilisatrice·eur (référence : ne pas modifier).
# Les niveaux 1-3 resserrent la mise en page : dernier recours seulement, si raccourcir le contenu n'a pas suffi.
LEVELS = [
    {"margin": "1.4cm", "tb": "1.2cm", "parskip": "2pt", "sec": "10pt", "secafter": "5pt", "item": "1pt", "entry": "4pt", "font": ""},
    {"margin": "1.2cm", "tb": "1.0cm", "parskip": "1pt", "sec": "7pt", "secafter": "3pt", "item": "0pt", "entry": "3pt", "font": ""},
    {"margin": "1.0cm", "tb": "0.8cm", "parskip": "1pt", "sec": "6pt", "secafter": "3pt", "item": "0pt", "entry": "2pt",
     "font": "\\linespread{0.96}"},
    {"margin": "1.0cm", "tb": "0.8cm", "parskip": "0pt", "sec": "5pt", "secafter": "2pt", "item": "0pt", "entry": "2pt",
     "font": "\\linespread{0.95}\\AtBeginDocument{\\fontsize{9.5}{11.2}\\selectfont}"},
]
SAFE_FILL = 0.97   # marge de sécurité : pdfLaTeX (Overleaf) et XeTeX (vérif locale) diffèrent un peu

PREAMBLE = r"""\documentclass[10pt,a4paper]{article}
\usepackage{iftex}
\ifPDFTeX
  \usepackage[utf8]{inputenc}
  \usepackage[T1]{fontenc}
\else
  \usepackage{fontspec}
\fi
\usepackage{lmodern}
\usepackage{textcomp}
\usepackage[margin=<<margin>>,top=<<tb>>,bottom=<<tb>>]{geometry}
\usepackage{xcolor}
\usepackage{enumitem}
\usepackage{titlesec}
\usepackage{tabularx}
\usepackage[hidelinks]{hyperref}
\urlstyle{same}
\definecolor{accent}{RGB}{31,78,140}
\pagestyle{empty}
\setlength{\parindent}{0pt}
\setlength{\parskip}{<<parskip>>}
\providecommand{\tightlist}{\setlength{\itemsep}{1pt}\setlength{\parskip}{0pt}}
\setlist[itemize]{leftmargin=1.2em,label={--},topsep=2pt,itemsep=<<item>>,parsep=0pt}
\titleformat{\section}{\color{accent}\scshape\large}{}{0pt}{}[\vspace{-6pt}{\color{accent}\rule{\linewidth}{0.6pt}}]
\titlespacing*{\section}{0pt}{<<sec>>}{<<secafter>>}
% \cventry{Organisation}{Dates}{Poste}{Lieu}
\newcommand{\cventry}[4]{\vspace{<<entry>>}\textbf{#1}\hfill\textit{#2}\\{\small\textit{#3}}\hfill{\small #4}\par\vspace{1pt}}
\newcommand{\cvsimple}[1]{\vspace{<<entry>>}\textbf{#1}\par\vspace{1pt}}
\newcommand{\tech}[1]{\\{\footnotesize\textit{#1}}}
\ifPDFTeX
  \DeclareUnicodeCharacter{2192}{\ensuremath{\rightarrow}}
  \DeclareUnicodeCharacter{2265}{\ensuremath{\geq}}
  \DeclareUnicodeCharacter{2264}{\ensuremath{\leq}}
  \DeclareUnicodeCharacter{00A0}{~}
  \DeclareUnicodeCharacter{202F}{\,}
\fi
<<font>>"""

# "### Poste — Organisation, Lieu (Dates)"  (lieu optionnel)
_TAIL = r"\s+(?P<org>.+?)(?:,\s*(?P<place>[^,()]+?))?\s*\((?P<dates>[^()]+)\)\s*$"
# le tiret cadratin « — » sépare poste et organisation ; « – » peut faire partie du poste
ENTRY_RES = [re.compile(r"^(?P<role>.+)\s+—" + _TAIL), re.compile(r"^(?P<role>.+?)\s+(?:–|--|-)" + _TAIL)]


_BULLET_ENTRY = re.compile(r"^[-*]\s+\*\*(?P<role>[^*]+?)\*\*\s*(?:—|–|--|-|,)\s*(?P<org>[^*]+?)"
                           r"(?:,\s*(?P<place>[^,()*]+?))?\s*\((?P<dates>[^()]*\d{4}[^()]*)\)\s*$")


def _pandoc_inline(md: str) -> str:
    out = subprocess.run(["pandoc", "-f", "markdown", "-t", "latex", "--wrap=none"],
                         input=md, capture_output=True, text=True, check=True).stdout.strip()
    return out


def _skills_table(block: str) -> str:
    """itemize dont chaque item commence par \\textbf{Catégorie:} -> tableau à 2 colonnes."""
    items = re.findall(r"\\item\s+(.*?)(?=\\item|\\end\{itemize\})", block, re.S)
    rows = []
    for it in items:
        m = re.match(r"\\textbf\{(.+?):?\}:?\s*(.*)", it.strip(), re.S)
        if not m:
            return block
        rows.append(f"\\textbf{{{m.group(1).rstrip(':').strip()}}} & {m.group(2).strip()} \\\\")
    return ("\\begin{tabularx}{\\linewidth}{@{}p{3.1cm}X@{}}\n" + "\n".join(rows) + "\n\\end{tabularx}")


def _preamble(level: int) -> str:
    out = PREAMBLE
    for k, v in LEVELS[level].items():
        out = out.replace(f"<<{k}>>", v)
    return out.replace("\\fi\n\n", "\\fi\n") if not LEVELS[level]["font"] else out


def md_to_latex(md: str, level: int = 0) -> str:
    lines = md.strip().splitlines()
    # ---- en-tête : "# Nom" puis ligne de contact "Titre · tel · email · liens"
    name = lines[0].lstrip("# ").strip()
    rest = lines[1:]
    contact_md = ""
    while rest and not rest[0].strip():
        rest = rest[1:]
    if rest and not rest[0].startswith("#"):
        contact_md, rest = rest[0], rest[1:]
    parts = [p.strip() for p in re.split(r"\s+·\s+", contact_md) if p.strip()]
    subtitle = ""
    if parts and not re.search(r"[@+\[\d]", parts[0]):
        subtitle, parts = parts[0], parts[1:]

    # ---- corps : entrées "###" remplacées par des repères, puis pandoc
    entries: dict[str, str] = {}
    body_lines = []
    for ln in rest:
        if ln.startswith("### "):
            key = f"CVENTRY{len(entries)}X"
            text = ln[4:].strip()
            m = next((m for rx in ENTRY_RES if (m := rx.match(text))), None)
            if m:
                f = {k: _pandoc_inline(v or "") for k, v in m.groupdict().items()}
                entries[key] = f"\\cventry{{{f['org']}}}{{{f['dates']}}}{{{f['role']}}}{{{f['place']}}}"
            else:
                entries[key] = f"\\cvsimple{{{_pandoc_inline(text)}}}"
            body_lines.append(f"\n{key}\n")
            continue
        # entrée écrite en puce ("- **Diplôme** — École, Ville (2022 – 2025)") -> même rendu qu'une entrée ###
        if (m := _BULLET_ENTRY.match(ln)):
            f = {k: _pandoc_inline(v or "") for k, v in m.groupdict().items()}
            key = f"CVENTRY{len(entries)}X"
            entries[key] = f"\\cventry{{{f['org']}}}{{{f['dates']}}}{{{f['role']}}}{{{f['place']}}}"
            body_lines.append(f"\n{key}\n")
            continue
        # ligne de technos en italique sous une puce -> retour à la ligne forcé
        if re.match(r"^\s+\*[^*].*\*\s*$", ln) and body_lines:
            body_lines[-1] = body_lines[-1].rstrip() + " TECHBREAK" + ln.strip()
            continue
        body_lines.append(ln)
    body = subprocess.run(["pandoc", "-f", "markdown-auto_identifiers", "-t", "latex", "--wrap=none",
                           "--shift-heading-level-by=-1"],
                          input="\n".join(body_lines), capture_output=True, text=True, check=True).stdout

    body = body.replace("\\section{", "\\section*{")
    body = re.sub(r"\\subsection\{(.*?)\}", r"\\cvsimple{\1}", body)
    for key, tex in entries.items():
        body = re.sub(rf"^{key}\s*$", lambda _m, t=tex: t, body, flags=re.M)
    body = re.sub(r"\s*TECHBREAK\s*\\emph\{(.*)\}\s*$", r"\\tech{\1}", body, flags=re.M)
    body = body.replace("TECHBREAK", " ")
    # sections de compétences en tableau
    def maybe_table(m):
        block = m.group(0)
        n_items = len(re.findall(r"\\item\b", block))
        n_cat = len(re.findall(r"\\item\s+\\textbf\{[^}]{1,40}:?\}:?", block))
        return _skills_table(block) if n_items >= 3 and n_items == n_cat else block
    body = re.sub(r"\\begin\{itemize\}.*?\\end\{itemize\}", maybe_table, body, flags=re.S)

    head = f"\\begin{{center}}\n{{\\LARGE\\bfseries {_pandoc_inline(name)}}}\\\\[2pt]\n"
    if subtitle:
        head += f"{_pandoc_inline(subtitle)}\\\\[1pt]\n"
    if parts:
        head += "{\\small " + " \\quad ".join(_pandoc_inline(p) for p in parts) + "}\n"
    head += "\\end{center}\n\\vspace{-8pt}\n"
    return _preamble(level) + "\n\\begin{document}\n" + head + body + "\n\\end{document}\n"


def measure(tex: str) -> tuple[int, float, bytes | None]:
    """Compile (tectonic) et renvoie (nombre de pages, remplissage de la dernière page 0-1, PDF)."""
    probe = tex.replace("\\end{document}",
                        "\\par\\immediate\\write16{CVFILL \\the\\pagetotal\\space\\the\\textheight}\n\\end{document}")
    with tempfile.TemporaryDirectory() as d:
        (Path(d) / "cv.tex").write_text(probe)
        r = subprocess.run(["tectonic", "-X", "compile", "--keep-logs", "cv.tex"], cwd=d,
                           capture_output=True, text=True, timeout=180)
        pdf = Path(d) / "cv.pdf"
        if r.returncode != 0 or not pdf.exists():
            raise RuntimeError(f"LaTeX ne compile pas : {(r.stderr or r.stdout)[-400:]}")
        log = (Path(d) / "cv.log").read_text(errors="replace")
        pages = int(m.group(1)) if (m := re.search(r"Output written on .*?\((\d+) pages?", log)) else _pdf_pages(pdf)
        m = re.search(r"CVFILL ([\d.]+)pt ([\d.]+)pt", log + r.stdout + r.stderr)
        fill = float(m.group(1)) / float(m.group(2)) if m else 1.0
        return pages, fill, pdf.read_bytes()


def _pdf_pages(pdf: Path) -> int:
    from pypdf import PdfReader
    return len(PdfReader(str(pdf)).pages)


def fit_one_page(md: str, max_level: int = 0) -> dict:
    """Premier niveau de mise en page (0..max_level) qui tient sur une page (avec marge de sécurité).
    max_level=0 : style exact uniquement. Renvoie {tex, pdf, level, pages, fill, fits}."""
    if not shutil.which("tectonic"):
        return {"tex": md_to_latex(md), "pdf": None, "level": 0, "pages": None, "fill": None, "fits": None}
    last = None
    for level in range(min(max_level, len(LEVELS) - 1) + 1):
        tex = md_to_latex(md, level)
        pages, fill, pdf = measure(tex)
        last = {"tex": tex, "pdf": pdf, "level": level, "pages": pages, "fill": fill, "fits": False}
        if pages == 1 and fill <= SAFE_FILL:
            return {**last, "fits": True}
    return last


def write_latex(md_path: Path, max_level: int = 0) -> dict:
    """Écrit CV_*.tex (une page si possible) et, si la compilation a réussi, le PDF LaTeX correspondant."""
    res = fit_one_page(md_path.read_text(), max_level)
    md_path.with_suffix(".tex").write_text(res["tex"])
    if res["pdf"]:
        md_path.with_suffix(".pdf").write_bytes(res["pdf"])
    return res
