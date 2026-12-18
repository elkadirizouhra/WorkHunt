"""Point d'entrée : jobhunt [run|review|init-cv|setup-gmail|test-mail]."""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import unicodedata
from datetime import date
from pathlib import Path

from . import CV_MASTER, OUTPUT, load_config, store
from .filters import prefilter
from .llm import ask
from .mailer import send, store_password
from .render import md_to_pdf_docx
from .sources import Job, enrich, fetch_all
from .tailor import score_jobs, shorten, tailor


def slug(s: str, n: int = 40) -> str:
    s = unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode()
    return re.sub(r"[^A-Za-z0-9]+", "-", s).strip("-")[:n] or "x"


def read_cv() -> str:
    if not CV_MASTER.exists():
        sys.exit("cv_master.md absent : lance d'abord `jobhunt init-cv chemin/vers/ton_cv.pdf`.")
    return CV_MASTER.read_text()


# ---------------------------------------------------------------- init-cv
IMPORT_SYSTEM = """Convertis ce CV (texte extrait d'un PDF/DOCX, mise en page cassée) en Markdown propre.
Reprends FIDÈLEMENT tout le contenu, sans rien ajouter, inventer ni résumer.
Structure : "# Prénom Nom", ligne de contact, puis sections "## ..." (Profil, Expérience,
Compétences, Formation, Certifications, Langues…), puces "-" pour les détails, "### Poste — Entreprise (dates)"."""


def cmd_init_cv(args, cfg):
    src = Path(args.file).expanduser()
    if src.suffix.lower() == ".pdf":
        from pypdf import PdfReader
        raw = "\n".join(p.extract_text() or "" for p in PdfReader(src).pages)
    elif src.suffix.lower() in (".docx", ".odt", ".md", ".txt"):
        raw = subprocess.run(["pandoc", str(src), "-t", "plain", "--wrap=none"],
                             capture_output=True, text=True, check=True).stdout
    else:
        sys.exit("Formats acceptés : .pdf .docx .odt .md .txt")
    if len(raw.strip()) < 200:
        sys.exit("Très peu de texte extrait : le PDF est peut-être une image scannée.")
    print("Conversion en Markdown…")
    out = ask(raw, {"type": "object", "properties": {"cv_markdown": {"type": "string"}},
                    "required": ["cv_markdown"]}, cfg["ai"]["model_tailor"], IMPORT_SYSTEM)
    CV_MASTER.write_text(out["cv_markdown"])
    print(f"✓ {CV_MASTER} créé. RELIS-LE et corrige-le : c'est la seule source de vérité.")


# ---------------------------------------------------------------- actions partagées (CLI + appli)
def tailor_and_save(db, cv: str, j: Job, analysis: dict, cfg: dict) -> Path:
    """Adapte le CV + lettre pour une offre, écrit le dossier, passe l'offre en 'pending'."""
    t = tailor(cv, j, analysis, cfg)
    day = OUTPUT / date.today().isoformat()
    day.mkdir(parents=True, exist_ok=True)
    idx = len([p for p in day.iterdir() if p.is_dir()]) + 1
    folder = day / f"{idx:02d}-{slug(j.company, 25)}-{slug(j.title, 30)}"
    folder.mkdir(parents=True, exist_ok=True)
    name = slug(cv.splitlines()[0].lstrip("# "), 30)
    cv_md = folder / f"CV_{name}_{slug(j.company, 20)}.md"
    cv_md.write_text(t["cv_markdown"])
    (folder / "lettre.md").write_text(t["cover_letter"])
    (folder / "offre.md").write_text(
        f"# {j.title} — {j.company}\n\nSource : {j.source}\nLien : {j.url}\n"
        f"Localisation : {j.location}\n\n{j.description}")
    t["changes"] = ([f"Angle métier : {t['business_focus']}"] + t["changes"]
                    + fit_cv_one_page(cv_md, j, cfg, t.get("keep"), t.get("business_focus", "")))
    a = {**analysis, **{k: t[k] for k in ("changes", "gaps", "email_subject")}}
    store.upsert(db, j, "pending", a["score"], a, folder)
    return folder


def fit_cv_one_page(cv_md: Path, j: Job, cfg: dict, keep: list[str] | None = None, focus: str = "") -> list[str]:
    """Une page, dans le style EXACT du CV d'origine : Claude retire du contenu (jamais n'en ajoute)
    jusqu'à 3 fois ; en tout dernier recours seulement, la mise en page est resserrée."""
    notes: list[str] = []
    fit = md_to_pdf_docx(cv_md)
    for _ in range(3):
        if fit["fits"] is not False:
            return notes
        total = (fit["pages"] - 1) + (fit["fill"] or 1)      # volume en pages
        cut = shorten(cv_md.read_text(), j, max(0.05, (total - 0.95) / total), cfg, keep, focus)
        cv_md.write_text(cut["cv_markdown"])
        notes += [f"Pour tenir sur une page : {r}" for r in cut["removed"]]
        fit = md_to_pdf_docx(cv_md)
    if fit["fits"] is False:
        fit = md_to_pdf_docx(cv_md, max_level=3)
        notes.append("Mise en page légèrement resserrée (dernier recours) pour tenir sur une page.")
    return notes


def send_application(db, cfg: dict, row) -> None:
    """Régénère le PDF (le CV a pu être modifié), m'envoie le dossier, passe en 'sent'."""
    a = json.loads(row["analysis"] or "{}")
    folder = Path(row["folder"])
    for md in folder.glob("CV_*.md"):
        md_to_pdf_docx(md)
    attachments = (sorted(folder.glob("CV_*.pdf")) + sorted(folder.glob("CV_*.docx"))
                   + sorted(folder.glob("CV_*.tex")))
    send(cfg, f"[JobHunt] {row['title']} — {row['company']}",
         _email_body(row, a, (folder / "lettre.md").read_text()), attachments)
    store.set_status(db, row["uid"], "sent")


# ---------------------------------------------------------------- run
def cmd_run(args, cfg):
    cv = read_cv()
    db = store.connect()
    ai = cfg["ai"]

    from . import companies as co
    blacklist, favorites = co.by_kind(db, "blacklist"), co.by_kind(db, "favorite")
    is_fav = lambda j: co.match_job(j, favorites) is not None

    print("① Récupération des offres" + (f" (★ {len(favorites)} favoris en premier)" if favorites else ""))
    jobs = fetch_all(cfg, favorites)
    store.backfill_details(db, jobs)
    known = store.known_uids(db)
    new = [j for j in jobs if j.uid not in known]
    print(f"   {len(jobs)} offres, dont {len(new)} nouvelles")
    blocked = [j for j in new if co.match_job(j, blacklist)]
    for j in blocked:
        store.upsert(db, j, "blocked")
    new = [j for j in new if j not in blocked]
    if blocked:
        print(f"   ⛔ {len(blocked)} offres d'entreprises en liste noire ignorées")

    print("② Pré-filtre (mots-clés, localisation, fraîcheur)")
    kept: list[Job] = []
    for j in new:
        if prefilter(j, cfg):
            kept.append(j)
        else:
            store.upsert(db, j, "filtered")
    print(f"   {len(kept)} retenues")
    if not kept:
        return None if getattr(args, "no_review", False) else cmd_review(args, cfg)

    kept = [enrich(j) for j in kept]   # description complète (DreamJob, sites carrière)
    from .filters import CONTRACT_TYPES, WORK_MODES, contract_type, is_multi_post, work_mode, years_required
    max_years = cfg["search"]["max_years_experience"]
    modes_ok = cfg["search"].get("work_modes", list(WORK_MODES))
    contracts_ok = cfg["search"].get("contract_types", list(CONTRACT_TYPES))
    for j in kept:                            # lus dans l'offre complète
        j.work_mode = work_mode(j) or ""
        j.contract_type = contract_type(j) or ""
    for j in [j for j in kept if (years_required(f"{j.title}\n{j.description}", is_multi_post(j)) or 0) > max_years
              or (j.work_mode and j.work_mode not in modes_ok)
              or (j.contract_type and j.contract_type not in contracts_ok)]:
        store.upsert(db, j, "filtered")
        kept.remove(j)
    print(f"③ Scoring IA ({ai['model_score']})")
    scores = score_jobs(cv, kept, cfg)
    for j in kept:   # l'IA a lu l'offre : son avis sur le mode de travail prime sur la détection par mots
        if scores.get(j.uid, {}).get("work_mode") in ("remote", "hybrid", "onsite"):
            j.work_mode = scores[j.uid]["work_mode"]
        if scores.get(j.uid, {}).get("contract_type", "unknown") != "unknown":
            j.contract_type = scores[j.uid]["contract_type"]
    too_senior = [j for j in kept if (scores.get(j.uid, {}).get("years_required") or 0) > max_years]
    bad_mode = [j for j in kept if j.uid in scores and j not in too_senior
                and ((j.work_mode or "unknown") not in modes_ok or (j.contract_type or "unknown") not in contracts_ok)]
    for j in too_senior + bad_mode:
        store.upsert(db, j, "filtered", scores[j.uid]["score"], scores[j.uid])
    kept = [j for j in kept if j not in too_senior and j not in bad_mode]
    print(f"   {len(too_senior)} écartées : plus de {max_years} ans d'expérience exigés")
    if bad_mode:
        print(f"   {len(bad_mode)} écartées : mode de travail ou type de contrat hors critères")
    ranked = sorted((j for j in kept if j.uid in scores),
                    key=lambda j: scores[j.uid]["score"], reverse=True)
    sc = lambda j: scores[j.uid]["score"]
    auto = ai.get("auto_tailor", False)
    best = [] if not auto else ([j for j in ranked if is_fav(j) and sc(j) >= ai["min_score_favorites"]][:ai["max_tailor_favorites"]]
            + [j for j in ranked if not is_fav(j) and sc(j) >= ai["min_score"]][:ai["max_tailor_per_run"]])
    for j in ranked:
        if j not in best:
            store.upsert(db, j, "scored", scores[j.uid]["score"], scores[j.uid])
    if not auto:
        print(f"\n✓ {len(ranked)} offres notées. Ouvre l'appli (jobhunt ui), choisis celles qui te plaisent "
              "et clique « Adapter mon CV ».")
        return
    n_fav = sum(1 for j in best if is_fav(j))
    print(f"   {len(best)} offres à adapter" + (f" (dont ★ {n_fav} chez tes favoris)" if n_fav else ""))

    print(f"④ Adaptation du CV ({ai['model_tailor']})")
    for i, j in enumerate(best, 1):
        print(f"   [{i}/{len(best)}] {'★ ' if is_fav(j) else ''}{scores[j.uid]['score']}  {j.title} — {j.company}")
        try:
            tailor_and_save(db, cv, j, scores[j.uid], cfg)
        except Exception as e:
            print(f"      échec : {e}")
    day = OUTPUT / date.today().isoformat()

    if getattr(args, "no_review", False):
        print(f"\n✓ Préparé. Lance `jobhunt review` pour approuver ({day}).")
        return
    cmd_review(args, cfg)


# ---------------------------------------------------------------- review
def _show(row, a):
    print("\n" + "─" * 72)
    print(f"{row['score']}/100  {row['title']} — {row['company']}   [{row['source']}]")
    print(row["url"])
    print(f"  {a.get('verdict', '')}")
    print(f"  ✓ {', '.join(a.get('matched', []))}")
    print(f"  ✗ {', '.join(a.get('missing', [])) or '—'}")
    print("  Modifications du CV :")
    for c in a.get("changes", []):
        print(f"    • {c}")
    if a.get("gaps"):
        print(f"  Manques (non ajoutés) : {', '.join(a['gaps'])}")
    print(f"  Dossier : {row['folder']}")


def _email_body(row, a, letter: str) -> str:
    return (f"{row['title']} — {row['company']}\n"
            f"Offre : {row['url']}\n(source : {row['source']})\n\n"
            f"Score : {row['score']}/100 — {a.get('verdict', '')}\n"
            f"Manques : {', '.join(a.get('gaps', [])) or 'aucun'}\n"
            f"Objet suggéré : {a.get('email_subject', '')}\n\n"
            f"──────── Lettre de motivation ────────\n\n{letter}\n")


def cmd_review(args, cfg):
    db = store.connect()
    rows = store.pending(db)
    if not rows:
        print("\nAucune offre en attente d'approbation.")
        return
    print(f"\n⑤ Approbation : {len(rows)} offre(s) en attente")
    for row in rows:
        a = json.loads(row["analysis"] or "{}")
        folder = Path(row["folder"])
        _show(row, a)
        while True:
            c = input("  [a]pprouver+m'envoyer  [o]uvrir CV  [l]ien offre  [r]ejeter  [s]auter  [q]uitter > ").strip().lower()
            if c == "o":
                subprocess.run(["open", *map(str, folder.glob("CV_*.pdf"))])
            elif c == "l":
                subprocess.run(["open", row["url"]])
            elif c == "r":
                store.set_status(db, row["uid"], "rejected")
                break
            elif c == "s":
                break
            elif c == "q":
                return
            elif c == "a":
                try:
                    send_application(db, cfg, row)
                except Exception as e:
                    print(f"  ✗ Envoi échoué : {e}")
                    continue
                print("  ✓ Envoyé dans ta boîte Gmail.")
                break


def cmd_ui(args, cfg):
    from .web import serve
    serve(args.port, open_browser=not args.no_open)


def cmd_alerts(args, cfg):
    """Diagnostic : expéditeurs reçus, puis offres extraites des alertes (rien n'est enregistré)."""
    from . import gas
    from .alerts import fetch_alerts
    print("Expéditeurs des sites d'emploi (14 derniers jours) :")
    for who, n in sorted(gas.call(cfg, "senders", days=14)["senders"].items(), key=lambda x: -x[1]):
        print(f"  {n:>3}  {who}")
    jobs = fetch_alerts(cfg, days=7)
    print(f"\n{len(jobs)} offre(s) extraite(s) des alertes des 7 derniers jours :")
    for j in jobs:
        print(f"  [{j.source.split()[0]}] {j.title[:55]:55} | {j.company[:25]:25} | {j.location[:25]}")


def cmd_test_mail(args, cfg):
    send(cfg, "[JobHunt] Test", "Si tu lis ceci, l'envoi Gmail fonctionne.", [])
    print("✓ Email de test envoyé.")


def main():
    p = argparse.ArgumentParser(prog="jobhunt", description="Recherche d'offres + CV adaptés")
    sub = p.add_subparsers(dest="cmd")
    r = sub.add_parser("run", help="(défaut) chercher, scorer, adapter, puis approbation")
    r.add_argument("--no-review", action="store_true", help="préparer seulement, approuver plus tard")
    sub.add_parser("review", help="reprendre l'approbation des offres en attente")
    i = sub.add_parser("init-cv", help="importer ton CV PDF/DOCX en cv_master.md")
    i.add_argument("file")
    u = sub.add_parser("ui", help="ouvrir l'application dans le navigateur")
    u.add_argument("--port", type=int, default=8765)
    u.add_argument("--no-open", action="store_true")
    sub.add_parser("setup-gmail", help="enregistrer le mot de passe d'application Gmail")
    sub.add_parser("test-mail", help="envoyer un email de test")
    sub.add_parser("setup-google", help="passerelle Gmail par script Google (réseau qui bloque IMAP/SMTP)")
    sub.add_parser("alerts", help="afficher les offres trouvées dans les emails d'alerte (sans rien enregistrer)")
    args = p.parse_args()
    cfg = load_config()
    {
        None: cmd_run, "run": cmd_run, "review": cmd_review, "init-cv": cmd_init_cv,
        "setup-gmail": lambda a, c: store_password(c), "ui": cmd_ui, "test-mail": cmd_test_mail,
        "setup-google": lambda a, c: __import__("jobhunt.gas", fromlist=["setup"]).setup(c), "alerts": cmd_alerts,
    }[args.cmd](args, cfg)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nInterrompu.")
