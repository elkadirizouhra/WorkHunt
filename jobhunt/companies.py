"""Entreprises favorites et liste noire (stockées dans la base, gérées depuis l'appli).

- blacklist : leurs offres ne sont jamais proposées (statut 'blocked').
- favorite  : leur site carrière est interrogé en premier (si une API publique est trouvée),
              leurs offres passent avec un seuil plus bas et sont adaptées en priorité.
"""
from __future__ import annotations

import concurrent.futures as cf
import json
import re
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime

from .sources import UA, Job

SCHEMA = """
CREATE TABLE IF NOT EXISTS company_prefs (
    name TEXT PRIMARY KEY,          -- nom tel que saisi
    kind TEXT NOT NULL,             -- favorite | blacklist
    ats TEXT, slug TEXT,            -- site carrière détecté (favoris)
    careers_url TEXT,               -- lien manuel si pas d'API
    added TEXT
)
"""
# mots retirés avant comparaison : "ALTEN Maroc SA" == "alten"
_NOISE = r"\b(maroc|morocco|ma|sa|sarl|sas|ltd|inc|group|groupe|holding|site carriere|careers?)\b"


def norm(name: str) -> str:
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode().lower()
    s = re.sub(r"[^a-z0-9]+", " ", s)
    s = re.sub(_NOISE, " ", s)
    return re.sub(r"\s+", " ", s).strip()


def ensure(db):
    db.execute(SCHEMA)


def all_prefs(db) -> list[dict]:
    ensure(db)
    return [dict(r) for r in db.execute("SELECT * FROM company_prefs ORDER BY kind, name COLLATE NOCASE")]


def by_kind(db, kind: str) -> list[dict]:
    return [p for p in all_prefs(db) if p["kind"] == kind]


def _mentions(pref_name: str, text: str) -> bool:
    n = norm(pref_name)
    return bool(n) and re.search(rf"\b{re.escape(n)}\b", norm(text)) is not None


def match(job_company: str, job_title: str, source: str, prefs: list[dict]) -> dict | None:
    """Entreprise de la liste concernée par cette offre (nom, ou titre pour les articles DreamJob)."""
    for p in prefs:
        if _mentions(p["name"], job_company) or (source == "DreamJob.ma" and _mentions(p["name"], job_title)):
            return p
    return None


def match_job(job: Job, prefs: list[dict]) -> dict | None:
    return match(job.company, job.title, job.source, prefs)


def set_pref(db, name: str, kind: str, ats=None, slug=None, careers_url=None):
    ensure(db)
    db.execute("""INSERT INTO company_prefs (name, kind, ats, slug, careers_url, added) VALUES (?,?,?,?,?,?)
                  ON CONFLICT(name) DO UPDATE SET kind=excluded.kind, ats=excluded.ats, slug=excluded.slug,
                  careers_url=COALESCE(excluded.careers_url, careers_url)""",
               (name.strip(), kind, ats, slug, careers_url, datetime.now().isoformat(timespec="seconds")))
    db.commit()


def remove_pref(db, name: str):
    ensure(db)
    db.execute("DELETE FROM company_prefs WHERE name=?", (name,))
    db.commit()


# ------------------------------------------------------------------ détection du site carrière
def _status_json(url: str):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=12) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None
    except Exception:
        return 0, None


def _probe(ats: str, slug: str) -> int | None:
    """Nombre d'offres si l'entreprise existe chez cet ATS, sinon None."""
    if ats == "smartrecruiters":
        code, d = _status_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings?limit=1")
        return d.get("totalFound") if code == 200 and d and d.get("totalFound") else None
    urls = {
        "greenhouse": f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs",
        "lever": f"https://api.lever.co/v0/postings/{slug}?mode=json",
        "recruitee": f"https://{slug}.recruitee.com/api/offers/",
        "workable": f"https://apply.workable.com/api/v1/widget/accounts/{slug}",
    }
    code, d = _status_json(urls[ats])
    if code != 200 or d is None:
        return None
    if ats == "greenhouse":
        return len(d.get("jobs", []))
    if ats == "lever":
        return len(d) if isinstance(d, list) else None
    if ats == "recruitee":
        return len(d.get("offers", []))
    return len(d.get("jobs", []))


def detect_ats(name: str) -> dict | None:
    """Essaie les identifiants probables ("Devoteam Maroc" -> devoteam, devoteam-maroc…) sur 5 ATS."""
    base = norm(name)
    raw = re.sub(r"[^a-z0-9 ]", "", unicodedata.normalize("NFKD", name.lower()).encode("ascii", "ignore").decode())
    cands = []
    for s in (base.replace(" ", ""), base.replace(" ", "-"), base.split(" ")[0] if base else "",
              raw.replace(" ", ""), raw.replace(" ", "-")):
        if s and s not in cands:
            cands.append(s)
    tries = [(ats, s) for s in cands for ats in ("smartrecruiters", "greenhouse", "lever", "recruitee", "workable")]
    with cf.ThreadPoolExecutor(12) as ex:
        results = list(ex.map(lambda t: (t, _probe(*t)), tries))
    found = [(t, n) for t, n in results if n]
    if not found:
        return None
    (ats, slug), n = max(found, key=lambda x: x[1])
    return {"ats": ats, "slug": slug, "count": n}


# ------------------------------------------------------------------ entreprises IT par ville
CITY_SCHEMA = """
CREATE TABLE IF NOT EXISTS city_companies (
    city TEXT NOT NULL, name TEXT NOT NULL,
    category TEXT, why TEXT, website TEXT, careers_url TEXT, source_url TEXT,
    found TEXT,
    PRIMARY KEY (city, name)
)
"""
CITIES = ["Casablanca", "Rabat", "Tanger", "Marrakech", "Fès", "Agadir", "Oujda", "Kénitra",
          "Meknès", "Tétouan", "Mohammedia", "El Jadida"]

_RESEARCH_SCHEMA = {
    "type": "object",
    "properties": {"companies": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "category": {"type": "string", "description": "ESN, éditeur, offshore, banque/DSI, startup, télécom…"},
            "why": {"type": "string", "description": "Activité IT dans la ville, 1 phrase en français"},
            "website": {"type": "string"}, "careers_url": {"type": "string"},
            "source_url": {"type": "string", "description": "Page web qui prouve la présence IT dans la ville"},
        },
        "required": ["name", "category", "why", "source_url"]}}},
    "required": ["companies"],
}


def city_offers(db, city: str | None) -> list[dict]:
    """Entreprises ayant publié des offres dans cette ville (None = tout le Maroc), données réelles de la base."""
    where, args = ("location LIKE ?", (f"%{city}%",)) if city else ("(location LIKE '%Maroc%' OR location LIKE '%Morocco%')", ())
    rows = db.execute(f"""SELECT company, source, count(*) AS n, max(first_seen) AS last
                         FROM jobs WHERE {where} AND company NOT IN ('', '—')
                         GROUP BY company ORDER BY n DESC""", args)
    return [dict(r) for r in rows]


def city_research(db, city: str | None) -> list[dict]:
    """Employeurs trouvés par recherche web pour une ville (None = toutes les villes)."""
    db.execute(CITY_SCHEMA)
    if city is None:
        return [dict(r) for r in db.execute("SELECT * FROM city_companies ORDER BY name COLLATE NOCASE")]
    return [dict(r) for r in db.execute("SELECT * FROM city_companies WHERE city=? ORDER BY name COLLATE NOCASE", (city,))]


def research_city(db, city: str, model: str = "sonnet", n: int = 20) -> int:
    """Recherche web (Claude + WebSearch) des employeurs IT de la ville ; résultats sourcés et mis en cache."""
    from .llm import ask
    ensure_city(db)
    known = [r["name"] for r in city_research(db, city)]
    prompt = (f"Trouve {n} entreprises qui recrutent des profils informatiques (développeurs, ingénieurs logiciel, "
              f"cloud, data) à {city}, Maroc : ESN, éditeurs de logiciels, centres offshore/nearshore, banques et "
              "assurances avec DSI, télécoms, startups tech. Uniquement des entreprises avec une présence IT réelle "
              f"à {city}, vérifiée par une source web (offre d'emploi récente, page de l'entreprise, presse). "
              "Pour chacune : nom, catégorie, pourquoi, site web, page carrière si trouvée, URL de la source. "
              "N'invente aucune entreprise ni aucune URL."
              + (f"\nDéjà connues, à NE PAS répéter : {', '.join(known)}." if known else ""))
    out = ask(prompt, _RESEARCH_SCHEMA, model, tools="WebSearch", timeout=900)
    now = datetime.now().isoformat(timespec="seconds")
    added = 0
    for c in out["companies"]:
        if not c.get("source_url", "").startswith("http"):
            continue   # pas de source -> on ne garde pas
        cur = db.execute("""INSERT OR IGNORE INTO city_companies
                            (city, name, category, why, website, careers_url, source_url, found)
                            VALUES (?,?,?,?,?,?,?,?)""",
                         (city, c["name"].strip(), c.get("category"), c.get("why"), c.get("website"),
                          c.get("careers_url"), c["source_url"], now))
        added += cur.rowcount
    db.commit()
    return added


CATEGORY_GROUPS = [   # catégories libres de la recherche web -> quelques familles pour filtrer
    ("Banque / Assurance", r"banque|bank|assurance|r[ée]assurance|finance|bourse"),
    ("Télécom", r"t[ée]l[ée]com|op[ée]rateur"),
    ("Éditeur de logiciels", r"[ée]diteur|software|saas|mon[ée]tique|paiement|fintech"),
    ("Startup", r"startup|start-up|studio"),
    ("ESN / Conseil", r"esn|ssii|conseil|consulting|int[ée]grateur|ing[ée]nierie|agence|digital"),
    ("Offshore / Centre de services", r"offshore|nearshore|centre de services|shared services|csp|bpo"),
]


def category_group(category: str) -> str:
    c = (category or "").lower()
    return next((g for g, rx in CATEGORY_GROUPS if re.search(rx, c)), "Autre")


# ------------------------------------------------------------------ vérification sur le site officiel
VERIFY_COLS = {"verified": "TEXT", "official_site": "TEXT", "presence": "TEXT", "presence_url": "TEXT",
               "careers_status": "TEXT", "open_jobs": "TEXT", "verify_note": "TEXT", "ats": "TEXT"}

# plateformes de recrutement utilisées par les sites carrière officiels (liens depuis le site de l'entreprise)
ATS_HOSTS = ("smartrecruiters.com", "greenhouse.io", "lever.co", "workable.com", "recruitee.com", "myworkdayjobs.com",
             "workday.com", "taleo.net", "successfactors.com", "successfactors.eu", "teamtailor.com", "icims.com",
             "jobvite.com", "bamboohr.com", "personio.de", "personio.com", "welcometothejungle.com", "breezy.hr",
             "jobs.sap.com", "oraclecloud.com", "csod.com", "flatchr.io", "talent-soft.com", "softy.pro",
             "digitalrecruiters.com", "careers-page.com", "zohorecruit.com", "ashbyhq.com", "jobylon.com")

_VERIFY_SYSTEM = """Tu vérifies une entreprise sur son SITE OFFICIEL, pour une personne qui cherche un poste
de développeur·se / ingénieur·e logiciel / cloud au Maroc.

Méthode :
1. Trouve le domaine officiel de l'entreprise (pas LinkedIn, pas un site d'offres comme Rekrute, Indeed,
   Emploi.ma, pas un annuaire). Pour un groupe international, préfère le site marocain s'il existe.
2. Ouvre (WebFetch) la page carrière officielle, ou la plateforme de recrutement vers laquelle le site officiel renvoie.
3. Relève les offres IT (développement, logiciel, cloud, data, DevOps, QA, support applicatif) OUVERTES
   au Maroc, avec le lien exact de chaque offre.
4. Vérifie sur le site officiel (page contact, implantations, à propos) que l'entreprise est présente dans la ville demandée.

Règles :
- Ne rapporte QUE ce que tu as lu sur le domaine officiel ou sur sa plateforme de recrutement. Aucune URL inventée.
- Si la page carrière ne s'affiche pas (JavaScript, blocage), mets careers_status = "unreadable" et ne devine pas.
- pages_read : toutes les URLs que tu as réellement ouvertes.
- note : 1 à 2 phrases en français, factuelles."""

_VERIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "official_site": {"type": "string", "description": "URL du site officiel, \"\" si introuvable"},
        "careers_url": {"type": "string", "description": "Page carrière officielle, \"\" si introuvable"},
        "presence": {"type": "string", "enum": ["confirmed", "other_city", "not_found"]},
        "presence_url": {"type": "string", "description": "Page officielle qui prouve la présence, \"\" sinon"},
        "careers_status": {"type": "string", "enum": ["open_it_jobs", "no_it_jobs", "unreadable", "no_careers_page"]},
        "jobs": {"type": "array", "items": {"type": "object", "properties": {
            "title": {"type": "string"}, "url": {"type": "string"}, "location": {"type": "string"}},
            "required": ["title", "url"]}},
        "pages_read": {"type": "array", "items": {"type": "string"}},
        "note": {"type": "string"},
    },
    "required": ["official_site", "careers_url", "presence", "careers_status", "jobs", "pages_read", "note"],
}


def ensure_city(db):
    db.execute(CITY_SCHEMA)
    have = {r[1] for r in db.execute("PRAGMA table_info(city_companies)")}
    for col, typ in VERIFY_COLS.items():
        if col not in have:
            db.execute(f"ALTER TABLE city_companies ADD COLUMN {col} {typ}")


def _host(url: str) -> str:
    import urllib.parse
    h = (urllib.parse.urlsplit(url).hostname or "").lower()
    return h[4:] if h.startswith("www.") else h


def _same_site(url: str, official: str) -> bool:
    """Même domaine que le site officiel (sous-domaines compris : careers.x.com) ou plateforme ATS connue."""
    h, o = _host(url), _host(official)
    if not h:
        return False
    root = ".".join(o.split(".")[-3:]) if o.endswith((".co.ma", ".org.ma", ".net.ma")) else ".".join(o.split(".")[-2:])
    return bool(o) and (h == o or h.endswith("." + root) or h == root) or any(h == a or h.endswith("." + a) for a in ATS_HOSTS)


def url_alive(url: str) -> bool | None:
    """True si la page répond, False si elle n'existe pas (404/410/DNS), None si on ne peut pas savoir (anti-robot)."""
    import urllib.error
    if not url.startswith(("http://", "https://")):
        return False
    req = urllib.request.Request(url, headers={"User-Agent": UA}, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=15):
            return True
    except urllib.error.HTTPError as e:
        return False if e.code in (404, 410) else None
    except urllib.error.URLError as e:
        import socket
        return False if isinstance(e.reason, socket.gaierror) else None   # domaine inexistant -> False
    except (TimeoutError, OSError):
        return None


def verify_company(db, city: str, name: str, model: str = "sonnet", keywords: list[str] | None = None) -> dict:
    """Vérifie une entreprise sur son site officiel ; enregistre et renvoie le résultat."""
    from .llm import ask
    from .sources import fetch_companies
    ensure_city(db)
    row = db.execute("SELECT * FROM city_companies WHERE city=? AND name=?", (city, name)).fetchone()
    if not row:
        raise ValueError(f"{name} inconnue à {city}")

    # 1. API officielle de recrutement (sans IA, données exactes)
    det = detect_ats(name)
    ats_jobs = []
    if det:
        ats_jobs = [{"title": j.title, "url": j.url, "location": j.location}
                    for j in fetch_companies([{"ats": det["ats"], "slug": det["slug"], "name": name}])]
        if keywords:
            ats_jobs = [j for j in ats_jobs if any(re.search(r"\b" + re.escape(k), j["title"].lower()) for k in keywords)]

    # 2. Site officiel lu par Claude
    hint = "\n".join(f"- {k} : {row[k]}" for k in ("website", "careers_url", "source_url") if row[k])
    prompt = (f"Entreprise : {name}\nVille à vérifier : {city}, Maroc\n"
              + (f"Indices déjà trouvés (à revérifier, pas forcément officiels) :\n{hint}\n" if hint else "")
              + (f"Sa plateforme de recrutement {det['ats']} a été trouvée ; concentre-toi sur le site officiel "
                 "et la présence dans la ville.\n" if det else ""))
    out = ask(prompt, _VERIFY_SCHEMA, model, _VERIFY_SYSTEM, timeout=600, tools="WebSearch,WebFetch")
    if not out["pages_read"] and not ats_jobs:
        raise ValueError("aucune page du site officiel n'a pu être lue (site injoignable ?) : reste non vérifiée")

    # 3. Contrôles côté serveur : domaine officiel, liens vivants
    official = out["official_site"] if out["official_site"].startswith("http") else ""
    if official and url_alive(official) is False:
        official = ""
    keep = lambda u: bool(u) and u.startswith("http") and bool(official) and _same_site(u, official) and url_alive(u) is not False
    careers = out["careers_url"] if keep(out["careers_url"]) else (row["careers_url"] or "")
    presence_url = out.get("presence_url", "") if keep(out.get("presence_url", "")) else ""
    jobs = [{**j, "origin": "api"} for j in ats_jobs]
    seen = {j["url"] for j in jobs}
    for j in out["jobs"]:
        if j["url"] not in seen and keep(j["url"]):
            jobs.append({"title": j["title"], "url": j["url"], "location": j.get("location", ""), "origin": "site"})
            seen.add(j["url"])
    dropped = len(out["jobs"]) - sum(1 for j in jobs if j["origin"] == "site")
    status = out["careers_status"]
    if jobs:
        status = "open_it_jobs"
    elif status == "open_it_jobs":
        status = "unreadable"   # Claude a vu des offres mais aucun lien n'a passé les contrôles
    presence = out["presence"] if (out["presence"] != "confirmed" or presence_url) else "not_found"
    note = out["note"] + (f" ({dropped} lien(s) rejeté(s) : hors site officiel ou page introuvable.)" if dropped else "")

    res = {"verified": datetime.now().isoformat(timespec="seconds"), "official_site": official,
           "careers_url": careers, "presence": presence, "presence_url": presence_url, "careers_status": status,
           "open_jobs": json.dumps(jobs, ensure_ascii=False), "verify_note": note, "ats": det and det["ats"]}
    if official and not row["website"]:
        res["website"] = official
    db.execute(f"UPDATE city_companies SET {', '.join(f'{k}=?' for k in res)} WHERE city=? AND name=?",
               (*res.values(), city, name))
    db.commit()
    return res
