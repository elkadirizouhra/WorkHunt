"""Application locale : http://127.0.0.1:8765 (n'écoute que sur ta machine)."""
from __future__ import annotations

import json
import subprocess
import threading
import webbrowser
from datetime import date
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_file

from . import CV_MASTER, DATA, ROOT, load_config, store
from . import companies as co
from .render import md_to_pdf_docx
from .filters import CONTRACT_TYPES, WORK_MODES, _word
from .sources import tidy_text

app = Flask(__name__, static_folder=str(Path(__file__).parent / "static"), static_url_path="/static")

VIEWS = {
    "todo": "status IN ('pending','scored')",      # retenues, pas encore décidées (avec ou sans CV)
    "ready": "status='pending'",                   # CV adapté, prêt à envoyer
    "today": "status NOT IN ('filtered','blocked') AND substr(first_seen,1,10)=:today",
    "sent": "status='sent'",
    "rejected": "status='rejected'",
    "all": "status NOT IN ('filtered','blocked')",
}
RUN_LOG = DATA / "last_run.log"
_run: dict = {"proc": None}
_lock = threading.Lock()


# ------------------------------------------------------------------ sécurité
@app.before_request
def same_origin_only():
    """Bloque les requêtes d'écriture venant d'un autre site (CSRF vers localhost)."""
    if request.method == "POST":
        origin = request.headers.get("Origin")
        if origin and origin.rstrip("/") != request.host_url.rstrip("/"):
            abort(403)
        if not request.is_json:
            abort(415)


def _row(job_id: int):
    db = store.connect()
    row = store.by_id(db, job_id)
    if not row:
        abort(404)
    return db, row


def _folder(row) -> Path | None:
    return Path(row["folder"]) if row["folder"] and Path(row["folder"]).exists() else None


def _summary(r, prefs: list[dict] | None = None) -> dict:
    a = json.loads(r["analysis"] or "{}")
    p = co.match(r["company"], r["title"], r["source"], prefs) if prefs else None
    return {"id": r["id"], "title": r["title"], "company": r["company"], "source": r["source"],
            "location": r["location"] or "", "status": r["status"], "score": r["score"],
            "verdict": a.get("verdict", ""), "posted": r["posted"], "first_seen": r["first_seen"],
            "years_required": a.get("years_required"), "work_mode": r["work_mode"] or "unknown",
            "contract_type": r["contract_type"] or "unknown", **_city_of(r["location"]),
            "pref": p["kind"] if p else None, "pref_name": p["name"] if p else None}


def _enum_clause(param: str, column: str, allowed: tuple) -> str:
    """Filtre ?param=a,b (valeurs validées contre une liste fixe : rien d'autre n'entre dans le SQL)."""
    raw = request.args.get(param)
    if not raw:
        return ""
    vals = [m for m in raw.split(",") if m in allowed]
    if not vals:
        return " AND 0"
    return f" AND COALESCE({column},'unknown') IN (" + ",".join(f"'{m}'" for m in vals) + ")"


# Villes du Maroc reconnues dans la localisation des offres (variantes d'écriture ; toutes en minuscules)
CITY_VARIANTS = {
    "Casablanca": ["casablanca"], "Rabat": ["rabat"], "Tanger": ["tanger", "tangier"],
    "Marrakech": ["marrakech", "marrakesh"], "Fès": ["fès", "fes,", "fes "], "Agadir": ["agadir"],
    "Kénitra": ["kénitra", "kenitra"], "Mohammedia": ["mohammedia"], "Bouskoura": ["bouskoura"],
    "Nouaceur": ["nouaceur"], "Salé": ["salé"], "Témara": ["témara", "temara"], "Meknès": ["meknès", "meknes"],
    "Oujda": ["oujda"], "Tétouan": ["tétouan", "tetouan"], "El Jadida": ["el jadida"], "Berrechid": ["berrechid"],
}
_IN_MA = ["maroc", "morocco"]


def _city_of(location: str | None) -> dict:
    """Ville canonique d'une offre (pour les filtres de l'interface) : même règles que _city_clause."""
    loc = (location or "").lower() + " "
    city = next((c for c, ws in CITY_VARIANTS.items() if any(w in loc for w in ws)), "")
    return {"city": city, "in_ma": bool(city) or any(w in loc for w in _IN_MA)}


def _like_any(words: list[str]) -> str:
    # valeurs fixes du code (jamais de saisie utilisateur) : pas d'injection possible
    return "(" + " OR ".join(f"lower(COALESCE(location,'')) LIKE '%{w}%'" for w in words) + ")"


def _city_clause(city: str | None) -> str:
    """?city=Casablanca, ?city=__ma (au Maroc, toutes villes), ?city=__intl (international / à distance)."""
    if not city:
        return ""
    all_ma = [w for v in CITY_VARIANTS.values() for w in v] + _IN_MA
    if city == "__ma":
        return " AND " + _like_any(all_ma)
    if city == "__intl":
        return " AND NOT " + _like_any(all_ma)
    if city in CITY_VARIANTS:
        return " AND " + _like_any(CITY_VARIANTS[city])
    return " AND 0"


def _modes_clause(with_city: bool = True) -> str:
    """?modes=remote,hybrid…, ?contracts=cdi,cdd… et ?city=…"""
    return (_enum_clause("modes", "work_mode", WORK_MODES)
            + _enum_clause("contracts", "contract_type", CONTRACT_TYPES)
            + (_city_clause(request.args.get("city")) if with_city else ""))


# ------------------------------------------------------------------ pages / état
@app.get("/")
def index():
    return app.send_static_file("index.html")


@app.get("/api/status")
def status():
    cfg = load_config()
    m = cfg["mail"]
    from . import gas
    gmail_ok = gas.configured(cfg)   # SMTP/IMAP bloqués sur ce réseau : seule la passerelle compte
    db = store.connect()
    # totaux par onglet sans filtre : chaque onglet a ses propres filtres, appliqués dans l'interface
    counts = {v: db.execute(f"SELECT count(*) FROM jobs WHERE ({w}) AND status != 'blocked'", {"today": date.today().isoformat()}).fetchone()[0]
              for v, w in VIEWS.items()}
    return jsonify(gmail_ok=gmail_ok, gmail=m["gmail_address"], cv_ok=CV_MASTER.exists(),
                   counts=counts, min_score=cfg["ai"]["min_score"], run=_run_state())


@app.get("/api/jobs")
def jobs():
    where = VIEWS.get(request.args.get("view", "todo"), VIEWS["todo"])
    db = store.connect()
    rows = db.execute(f"SELECT rowid AS id, * FROM jobs WHERE ({where}){_modes_clause()} "
                      "ORDER BY (status='pending') DESC, score DESC, first_seen DESC LIMIT 300",
                      {"today": date.today().isoformat()})
    prefs = co.all_prefs(db)
    out = [_summary(r, prefs) for r in rows]
    out = [j for j in out if j["pref"] != "blacklist"]
    # CV prêts d'abord, puis favoris, puis score
    out.sort(key=lambda j: (j["status"] != "pending", j["pref"] != "favorite", -(j["score"] or 0)))
    return jsonify(out)


@app.get("/api/offer-cities")
def offer_cities():
    """Nombre d'offres par ville pour la vue et les filtres (mode, contrat) en cours."""
    where = VIEWS.get(request.args.get("view", "todo"), VIEWS["todo"])
    db = store.connect()
    base = f"SELECT count(*) FROM jobs WHERE ({where}){_modes_clause(with_city=False)}"
    p = {"today": date.today().isoformat()}
    n = lambda clause: db.execute(base + clause, p).fetchone()[0]
    cities = [{"value": c, "label": c, "n": k} for c in CITY_VARIANTS if (k := n(_city_clause(c)))]
    return jsonify(cities=sorted(cities, key=lambda c: -c["n"]), ma=n(_city_clause("__ma")),
                   intl=n(_city_clause("__intl")), total=n(""))


@app.get("/api/jobs/<int:job_id>")
def job_detail(job_id):
    db, row = _row(job_id)
    a = json.loads(row["analysis"] or "{}")
    folder = _folder(row)
    cv_md = next(folder.glob("CV_*.md"), None) if folder else None
    description = row["description"]
    if not description and folder and (folder / "offre.md").exists():
        description = (folder / "offre.md").read_text()
    return jsonify({
        **_summary(row, co.all_prefs(db)), "url": row["url"], "tags": json.loads(row["tags"] or "[]"),
        "description": tidy_text(description or ""), "analysis": a,
        "has_cv": bool(cv_md), "cv_md": cv_md.read_text() if cv_md else "",
        "letter": (folder / "lettre.md").read_text() if folder and (folder / "lettre.md").exists() else "",
        "cv_tex": next(folder.glob("CV_*.tex")).read_text() if folder and any(folder.glob("CV_*.tex")) else "",
        "folder": str(folder) if folder else None,
        "fit": json.loads((folder / "fit.json").read_text()) if folder and (folder / "fit.json").exists() else None,
    })


# ------------------------------------------------------------------ fichiers
@app.get("/api/jobs/<int:job_id>/file/<kind>")
def job_file(job_id, kind):
    if kind not in ("pdf", "docx", "html", "tex"):
        abort(404)
    _, row = _row(job_id)
    folder = _folder(row)
    f = next(folder.glob(f"CV_*.{kind}"), None) if folder else None
    if not f:
        abort(404)
    resp = send_file(f, as_attachment=(kind in ("docx", "tex")), download_name=f.name, max_age=0)
    if kind == "html":   # aperçu : aucun script autorisé dans le CV affiché
        resp.headers["Content-Security-Policy"] = "default-src 'none'; style-src 'unsafe-inline'; img-src data:"
    return resp


# ------------------------------------------------------------------ actions
@app.post("/api/jobs/<int:job_id>/cv")
def save_cv(job_id):
    _, row = _row(job_id)
    folder = _folder(row)
    cv_md = next(folder.glob("CV_*.md"), None) if folder else None
    if not cv_md:
        abort(404)
    cv_md.write_text(request.json["text"])
    return jsonify(ok=True, fit=md_to_pdf_docx(cv_md))


@app.post("/api/jobs/<int:job_id>/letter")
def save_letter(job_id):
    _, row = _row(job_id)
    folder = _folder(row)
    if not folder:
        abort(404)
    (folder / "lettre.md").write_text(request.json["text"])
    return jsonify(ok=True)


@app.post("/api/jobs/<int:job_id>/status")
def set_status(job_id):
    db, row = _row(job_id)
    new = request.json["status"]
    if new not in ("rejected", "sent", "pending", "scored"):
        abort(400)
    if new == "pending" and not _folder(row):
        new = "scored"   # "restaurer" une offre sans CV adapté
    store.set_status(db, row["uid"], new)
    return jsonify(ok=True, status=new)


@app.post("/api/jobs/<int:job_id>/tailor")
def tailor_job(job_id):
    from .cli import read_cv, tailor_and_save
    db, row = _row(job_id)
    if not row["description"]:
        return jsonify(error="Description de l'offre indisponible : relance une recherche."), 400
    cfg = load_config()
    a = json.loads(row["analysis"] or "{}") or {"score": row["score"]}
    try:
        tailor_and_save(db, read_cv(), store.job_from_row(row), {**a, "score": row["score"]}, cfg)
    except Exception as e:
        return jsonify(error=str(e)), 500
    return jsonify(ok=True)


@app.post("/api/jobs/<int:job_id>/send")
def send_job(job_id):
    from .cli import send_application
    db, row = _row(job_id)
    if not _folder(row):
        return jsonify(error="Aucun CV adapté pour cette offre."), 400
    try:
        send_application(db, load_config(), row)
    except Exception as e:
        return jsonify(error=str(e)), 500
    return jsonify(ok=True, url=row["url"])


# ------------------------------------------------------------------ entreprises : favoris / liste noire / villes
@app.get("/api/companies")
def companies_list():
    db = store.connect()
    prefs = co.all_prefs(db)
    return jsonify(favorites=[p for p in prefs if p["kind"] == "favorite"],
                   blacklist=[p for p in prefs if p["kind"] == "blacklist"], cities=[ALL_CITIES, *co.CITIES],
                   groups=[g for g, _ in co.CATEGORY_GROUPS] + ["Autre"])


@app.post("/api/companies")
def companies_add():
    name = (request.json.get("name") or "").strip()
    kind = request.json.get("kind")
    if not name or kind not in ("favorite", "blacklist"):
        abort(400)
    db = store.connect()
    det = None
    if kind == "favorite":
        det = co.detect_ats(name)   # cherche son site carrière (API publique)
        co.set_pref(db, name, kind, det and det["ats"], det and det["slug"], request.json.get("careers_url"))
    else:
        co.set_pref(db, name, kind, careers_url=request.json.get("careers_url"))
        # masque tout de suite les offres déjà en base (sauf celles déjà envoyées)
        bl = [{"name": name}]
        for r in db.execute("SELECT uid, company, title, source FROM jobs WHERE status NOT IN ('sent','blocked')").fetchall():
            if co.match(r["company"], r["title"], r["source"], bl):
                db.execute("UPDATE jobs SET status='blocked' WHERE uid=?", (r["uid"],))
        db.commit()
    return jsonify(ok=True, detected=det)


@app.post("/api/companies/remove")
def companies_remove():
    name = request.json.get("name", "")
    db = store.connect()
    was = next((p for p in co.all_prefs(db) if p["name"] == name), None)
    co.remove_pref(db, name)
    if was and was["kind"] == "blacklist":
        # ses offres bloquées seront ré-évaluées à la prochaine recherche
        bl = [{"name": name}]
        for r in db.execute("SELECT uid, company, title, source FROM jobs WHERE status='blocked'").fetchall():
            if co.match(r["company"], r["title"], r["source"], bl):
                db.execute("DELETE FROM jobs WHERE uid=?", (r["uid"],))
        db.commit()
    return jsonify(ok=True)


ALL_CITIES = "Toutes les villes"


@app.get("/api/cities/<city>")
def city_view(city):
    if city != ALL_CITIES and city not in co.CITIES:
        abort(404)
    db = store.connect()
    prefs = co.all_prefs(db)
    def tag(name):
        p = co.match(name, "", "", prefs)
        return p["kind"] if p else None
    which = None if city == ALL_CITIES else city
    offers = [{**o, "pref": tag(o["company"])} for o in co.city_offers(db, which)]
    def n_offers(name):   # offres de cet employeur déjà vues par tes recherches
        return sum(o["n"] for o in offers if co.match(o["company"], "", "", [{"name": name}])
                   or co.match(name, "", "", [{"name": o["company"]}]))
    excl = load_config()["search"]["exclude_title"] + ["expert", "architect", "architecte", "chef de projet"]
    def jobs_of(r):   # offres ouvertes, celles accessibles à ton profil en premier
        jobs = [{**j, "fits": not any(_word(w.strip(), j["title"].lower()) for w in excl)}
                for j in json.loads(r["open_jobs"] or "[]")]
        return sorted(jobs, key=lambda j: not j["fits"])
    research = [{**r, "pref": tag(r["name"]), "group": co.category_group(r["category"]), "n_offers": n_offers(r["name"]),
                 "open_jobs": jobs_of(r)}
                for r in co.city_research(db, which)]
    return jsonify(city=city, offers=offers, research=research)


_research: dict[str, dict] = {}   # ville -> {"running", "added", "error"}


def _research_worker(city: str):
    try:
        n = co.research_city(store.connect(), city, load_config()["ai"]["model_tailor"], n=12)
        _research[city] = {"running": False, "added": n, "error": None}
    except Exception as e:
        _research[city] = {"running": False, "added": 0, "error": str(e)}


@app.post("/api/cities/<city>/research")
def city_research_start(city):
    """Lance la recherche web en arrière-plan (plusieurs minutes) ; suivre avec GET .../research."""
    if city not in co.CITIES:
        abort(404)
    with _lock:
        if not _research.get(city, {}).get("running"):
            _research[city] = {"running": True, "added": 0, "error": None}
            threading.Thread(target=_research_worker, args=(city,), daemon=True).start()
    return jsonify(_research[city])


@app.get("/api/cities/<city>/research")
def city_research_state(city):
    return jsonify(_research.get(city, {"running": False, "added": 0, "error": None}))


# ------------------------------------------------------------------ vérification sur le site officiel (file d'attente)
_verify: dict = {"queue": [], "running": [], "done": 0, "total": 0, "errors": [], "workers": 0}
VERIFY_WORKERS = 3   # vérifications en parallèle (chacune 1 à 4 min)


def _verify_worker():
    cfg = load_config()
    db = store.connect()
    while True:
        with _lock:
            if not _verify["queue"]:
                _verify["workers"] -= 1
                return
            item = _verify["queue"].pop(0)
            _verify["running"].append(item)
        for attempt in (1, 2):   # une nouvelle tentative : sites lents, coupure réseau passagère
            try:
                co.verify_company(db, item["city"], item["name"], cfg["ai"]["model_tailor"], cfg["search"]["keywords"])
                break
            except Exception as e:
                if attempt == 2:
                    with _lock:
                        _verify["errors"].append(f"{item['name']} : {str(e)[:200]}")
        with _lock:
            _verify["running"].remove(item)
            _verify["done"] += 1


def _verify_state() -> dict:
    with _lock:
        return {"queued": len(_verify["queue"]), "running": [i["name"] for i in _verify["running"]],
                "done": _verify["done"], "total": _verify["total"], "errors": _verify["errors"][-5:],
                "active": bool(_verify["queue"] or _verify["running"])}


@app.post("/api/companies/verify")
def verify_start():
    items = [{"city": str(i.get("city", "")), "name": str(i.get("name", ""))} for i in request.json.get("items", [])]
    items = [i for i in items if i["city"] in co.CITIES and i["name"]]
    with _lock:
        if not (_verify["queue"] or _verify["running"]):
            _verify.update(done=0, total=0, errors=[])
        pending = _verify["queue"] + _verify["running"]
        new = [i for i in items if i not in pending]
        _verify["queue"] += new
        _verify["total"] += len(new)
        start = min(VERIFY_WORKERS - _verify["workers"], len(_verify["queue"]))
        _verify["workers"] += max(start, 0)
    for _ in range(max(start, 0)):
        threading.Thread(target=_verify_worker, daemon=True).start()
    return jsonify(_verify_state())


@app.get("/api/companies/verify")
def verify_state():
    return jsonify(_verify_state())


# ------------------------------------------------------------------ recherche en arrière-plan
def _run_state() -> dict:
    p = _run["proc"]
    running = p is not None and p.poll() is None
    log = RUN_LOG.read_text()[-4000:] if RUN_LOG.exists() else ""
    return {"running": running, "log": log, "exit": None if running or p is None else p.returncode}


@app.post("/api/run")
def start_run():
    with _lock:
        if _run["proc"] and _run["proc"].poll() is None:
            return jsonify(_run_state())
        logf = open(RUN_LOG, "w")
        _run["proc"] = subprocess.Popen(
            [str(ROOT / ".venv/bin/python"), "-u", "-m", "jobhunt.cli", "run", "--no-review"],
            cwd=ROOT, stdout=logf, stderr=subprocess.STDOUT)
    return jsonify(_run_state())


@app.get("/api/run")
def run_state():
    return jsonify(_run_state())


def serve(port: int = 8765, open_browser: bool = True):
    url = f"http://127.0.0.1:{port}"
    print(f"JobHunt → {url}   (Ctrl+C pour arrêter)")
    if open_browser:
        threading.Timer(1.0, lambda: webbrowser.open(url)).start()
    app.run(host="127.0.0.1", port=port, debug=False, threaded=True)
