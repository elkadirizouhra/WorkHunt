"""Récupère les offres depuis des APIs publiques et les normalise en Job.

Conditions d'usage : Remotive, Remote OK, Jobicy et Himalayas demandent de citer la source et de
garder le lien d'origine. On le fait dans chaque email (job.source + job.url),
et on n'appelle chaque API qu'une fois par exécution.
"""
from __future__ import annotations

import html
import json
import re
import xml.etree.ElementTree as ET
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser

UA = "Mozilla/5.0 (Macintosh) job-hunter-personal/1.0"


@dataclass
class Job:
    uid: str            # "source:id", unique
    source: str         # Remotive / Arbeitnow / Remote OK
    title: str
    company: str
    url: str
    location: str
    tags: list[str]
    description: str    # texte brut, sans HTML
    posted: datetime | None
    work_mode: str = ""  # remote / hybrid / onsite si connu ("" = à déduire du texte)
    contract_type: str = ""  # cdi / cdd / freelance / parttime / stage / interim si la source le dit

    @property
    def age_days(self) -> float:
        if not self.posted:
            return 0.0
        return (datetime.now(timezone.utc) - self.posted).total_seconds() / 86400

    @property
    def haystack(self) -> str:
        """Titre + tags + description en minuscules, pratique pour les filtres."""
        return " ".join([self.title, " ".join(self.tags), self.description]).lower()


class _Text(HTMLParser):
    BREAKS = {"p", "br", "li", "div", "h1", "h2", "h3", "h4", "tr", "ul"}

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BREAKS:
            self.parts.append("\n")
        if tag == "li":
            self.parts.append("- ")

    def handle_data(self, data):
        self.parts.append(data)


def contract_hint(raw) -> str:
    """Type de contrat fourni par une API ("Full Time", "Contractor", ["Full-Time"], "fulltime_fixed_term"…)."""
    t = " ".join(raw) if isinstance(raw, list) else str(raw or "")
    t = t.lower().replace("-", " ").replace("_", " ")
    if not t.strip():
        return ""
    if any(w in t for w in ("intern", "stage", "apprentice", "trainee", "werkstudent", "praktikum")):
        return "stage"
    if any(w in t for w in ("fixed term", "temporary", "befristet")) and "unbefristet" not in t:
        return "cdd"
    if any(w in t for w in ("contractor", "contract", "freelance", "freiberuf")):
        return "freelance"
    if "part time" in t or "teilzeit" in t:
        return "parttime"
    if any(w in t for w in ("full time", "fulltime", "permanent", "unbefristet", "vollzeit")):
        return "cdi"
    return ""


def html_to_text(html: str) -> str:
    p = _Text()
    p.feed(html or "")
    return tidy_text("".join(p.parts))


def tidy_text(text: str) -> str:
    """Nettoie le texte : espaces, lignes vides, puces '-' isolées (<li><p>…</p></li>)."""
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"(?m)^ *- *\n\s*", "- ", text)        # "-\n\ntexte" -> "- texte"
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    text = re.sub(r"\n\n(?=- )", "\n", text)              # pas de ligne vide entre puces
    return "\n".join(l.strip() for l in text.splitlines()).strip()


def _get_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def _iso(s: str | None) -> datetime | None:
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _epoch(n) -> datetime | None:
    try:
        return datetime.fromtimestamp(int(n), tz=timezone.utc)
    except (TypeError, ValueError):
        return None


def fetch_remotive(categories: list[str]) -> list[Job]:
    jobs = []
    for cat in categories:
        data = _get_json(f"https://remotive.com/api/remote-jobs?category={cat}")
        for j in data.get("jobs", []):
            jobs.append(Job(
                uid=f"remotive:{j['id']}", source="Remotive",
                title=j.get("title", ""), company=j.get("company_name", ""),
                url=j.get("url", ""), location=j.get("candidate_required_location", ""),
                tags=j.get("tags") or [], description=html_to_text(j.get("description", "")),
                posted=_iso(j.get("publication_date")), contract_type=contract_hint(j.get("job_type")),
            ))
    return jobs


def fetch_arbeitnow(pages: int) -> list[Job]:
    jobs = []
    for page in range(1, pages + 1):
        data = _get_json(f"https://www.arbeitnow.com/api/job-board-api?page={page}")
        for j in data.get("data", []):
            if not j.get("remote"):
                continue
            jobs.append(Job(
                uid=f"arbeitnow:{j['slug']}", source="Arbeitnow",
                title=j.get("title", ""), company=j.get("company_name", ""),
                url=j.get("url", ""), location=j.get("location", ""),
                tags=j.get("tags") or [], description=html_to_text(j.get("description", "")),
                posted=_epoch(j.get("created_at")), contract_type=contract_hint(j.get("job_types")),
            ))
    return jobs


def fetch_remoteok() -> list[Job]:
    data = _get_json("https://remoteok.com/api")
    jobs = []
    for j in data[1:]:  # data[0] = mention légale
        jobs.append(Job(
            uid=f"remoteok:{j['id']}", source="Remote OK",
            title=j.get("position", ""), company=j.get("company", ""),
            url=j.get("url", ""), location=j.get("location", ""),
            tags=j.get("tags") or [], description=html_to_text(j.get("description", "")),
            posted=_epoch(j.get("epoch")),
        ))
    return jobs


def fetch_himalayas(queries: list[str], pages: int) -> list[Job]:
    """Recherche filtrée côté serveur : offres ouvertes au Maroc ou au monde entier."""
    jobs = []
    for q in queries:
        for page in range(1, pages + 1):
            url = ("https://himalayas.app/jobs/api/search?country=Morocco&worldwide=true&sort=recent"
                   f"&q={urllib.parse.quote(q)}&page={page}")
            batch = _get_json(url).get("jobs", [])
            for j in batch:
                restr = j.get("locationRestrictions") or []
                jobs.append(Job(
                    uid=f"himalayas:{j['guid']}", source="Himalayas",
                    title=j.get("title", ""), company=j.get("companyName", ""),
                    url=j.get("applicationLink") or j["guid"],
                    location=", ".join(restr) if restr else "Worldwide",
                    tags=[c.replace("-", " ") for c in (j.get("categories") or [])],
                    description=html_to_text(j.get("description", "")),
                    posted=_epoch(j.get("pubDate")), contract_type=contract_hint(j.get("employmentType")),
                ))
            if len(batch) < 20:
                break
    return jobs


def fetch_jobicy(industries: list[str]) -> list[Job]:
    jobs = []
    for ind in industries:
        data = _get_json(f"https://jobicy.com/api/v2/remote-jobs?count=50&industry={ind}")
        for j in data.get("jobs", []):
            jobs.append(Job(
                uid=f"jobicy:{j['id']}", source="Jobicy",
                title=html_to_text(j.get("jobTitle", "")), company=j.get("companyName", ""),
                url=j.get("url", ""), location=j.get("jobGeo", ""),
                tags=(j.get("jobIndustry") or []) + (j.get("jobLevelSlugs") or []),
                description=html_to_text(j.get("jobDescription", "")),
                posted=_iso(j.get("pubDate")), contract_type=contract_hint(j.get("jobType")),
            ))
    return jobs


# ------------------------------------------------------------------ Maroc : DreamJob.ma (flux RSS public)
# robots.txt de DreamJob : flux et articles autorisés ; /?s= (recherche) et /wp-json/ interdits -> non utilisés.
# Rekrute et Emploi.ma interdisent l'accès automatique à leurs offres -> volontairement absents.
MA_CITIES = ["Casablanca", "Rabat", "Tanger", "Marrakech", "Fès", "Fes", "Agadir", "Kénitra", "Mohammedia",
             "Bouskoura", "Nouaceur", "Salé", "Témara", "Meknès", "Oujda", "Tétouan", "El Jadida", "Berrechid"]


def _parse_rss(raw: str) -> ET.Element:
    """Les flux WordPress contiennent des entités HTML (&rsquo;) que le XML strict refuse."""
    keep = {"amp", "lt", "gt", "quot", "apos"}

    def fix(m):
        name = m.group(1)
        if name in keep or name not in html.entities.name2codepoint:
            return m.group(0)
        return f"&#{html.entities.name2codepoint[name]};"
    return ET.fromstring(re.sub(r"&([a-zA-Z][a-zA-Z0-9]*);", fix, raw))


def _get_text(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", errors="replace")


def fetch_dreamjob(feeds: list[str]) -> list[Job]:
    jobs = []
    for feed in feeds:
        root = _parse_rss(_get_text(f"https://www.dreamjob.ma/{feed.strip('/')}/feed/"))
        for it in root.findall(".//item"):
            title = (it.findtext("title") or "").strip()
            cats = [c.text or "" for c in it.findall("category")]
            text = " ".join([title] + cats)
            cities = [c for c in MA_CITIES if c.lower() in text.lower()]
            remote = "distance" in text.lower() or "remote" in text.lower()
            excerpt = it.findtext("{http://purl.org/rss/1.0/modules/content/}encoded") or it.findtext("description") or ""
            excerpt = re.sub(r"L.article .* est apparu en premier sur .*", "", html_to_text(excerpt), flags=re.S)
            company = dreamjob_company(title)
            link = it.findtext("link") or ""
            jobs.append(Job(
                uid=f"dreamjob:{link.rstrip('/').rsplit('/', 1)[-1]}", source="DreamJob.ma",
                title=title, company=company, url=link,
                location=", ".join(cities + (["Remote"] if remote else [])) + (", Maroc" if cities else "Maroc"),
                tags=["informatique"] + [c for c in cats if c not in ("A la une", "Emploi Maroc")],
                description=excerpt.strip(),
                posted=_rfc822(it.findtext("pubDate")),
            ))
    return jobs


# ------------------------------------------------------------------ Sites carrière d'entreprises (API publiques ATS)
def fetch_companies(companies: list[dict]) -> list[Job]:
    """Offres publiées par des entreprises via leur logiciel de recrutement (API publiques
    prévues pour afficher les offres sur leur site carrière). Seules les offres au Maroc sont gardées."""
    jobs = []
    for c in companies:
        ats, slug, name = c["ats"], c["slug"], c.get("name", c["slug"])
        try:
            if ats == "smartrecruiters":
                offset, total = 0, 1
                while offset < total and offset < 500:
                    d = _get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings"
                                  f"?country=ma&limit=100&offset={offset}")
                    total = d.get("totalFound", 0)
                    for j in d.get("content", []):
                        loc = j.get("location") or {}
                        jobs.append(Job(
                            uid=f"sr:{slug}:{j['id']}", source=f"{name} (site carrière)",
                            title=j.get("name", ""), company=name,
                            url=f"https://jobs.smartrecruiters.com/{(j.get('company') or {}).get('identifier', slug)}/{j['id']}",
                            location=f"{loc.get('city', '')}, Maroc" + (", Remote" if loc.get("remote") else ""),
                            tags=[(j.get("function") or {}).get("label", ""), (j.get("experienceLevel") or {}).get("label", "")],
                            description="", posted=_iso(j.get("releasedDate")),
                            work_mode="remote" if loc.get("remote") else "hybrid" if loc.get("hybrid") else "",
                            contract_type=contract_hint((j.get("typeOfEmployment") or {}).get("label")),
                        ))
                    offset += 100
            elif ats == "greenhouse":
                d = _get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true")
                for j in d.get("jobs", []):
                    loc = (j.get("location") or {}).get("name", "")
                    if _in_morocco(loc):
                        jobs.append(Job(uid=f"gh:{slug}:{j['id']}", source=f"{name} (site carrière)",
                                        title=j["title"], company=name, url=j.get("absolute_url", ""),
                                        location=loc, tags=[], posted=_iso(j.get("updated_at")),
                                        description=html_to_text(html.unescape(j.get("content", "")))))
            elif ats == "lever":
                for j in _get_json(f"https://api.lever.co/v0/postings/{slug}?mode=json"):
                    loc = (j.get("categories") or {}).get("location", "")
                    if _in_morocco(loc):
                        jobs.append(Job(uid=f"lever:{slug}:{j['id']}", source=f"{name} (site carrière)",
                                        title=j["text"], company=name, url=j.get("hostedUrl", ""),
                                        location=loc, tags=[(j.get("categories") or {}).get("team", "")],
                                        description=j.get("descriptionPlain", ""), posted=_epoch((j.get("createdAt") or 0) // 1000),
                                        work_mode={"remote": "remote", "hybrid": "hybrid", "onsite": "onsite",
                                                   "on-site": "onsite"}.get(j.get("workplaceType") or "", ""),
                                        contract_type=contract_hint((j.get("categories") or {}).get("commitment"))))
            elif ats == "workable":
                for j in _get_json(f"https://apply.workable.com/api/v1/widget/accounts/{slug}").get("jobs", []):
                    loc = f"{j.get('city', '')} {j.get('country', '')}"
                    if _in_morocco(loc):
                        jobs.append(Job(uid=f"workable:{slug}:{j.get('shortcode')}", source=f"{name} (site carrière)",
                                        title=j["title"], company=name, url=j.get("url", ""),
                                        location=f"{j.get('city', '')}, Maroc", tags=[j.get("department", "")],
                                        description="", posted=_iso(j.get("published_on")),
                                        work_mode="remote" if j.get("telecommuting") else "",
                                        contract_type=contract_hint(j.get("employment_type"))))
            elif ats == "recruitee":
                for j in _get_json(f"https://{slug}.recruitee.com/api/offers/").get("offers", []):
                    loc = f"{j.get('location', '')} {j.get('country_code', '')}"
                    if _in_morocco(loc) or j.get("country_code") == "MA":
                        jobs.append(Job(uid=f"recruitee:{slug}:{j['id']}", source=f"{name} (site carrière)",
                                        title=j["title"], company=name, url=j.get("careers_url", ""),
                                        location=j.get("location", "Maroc"), tags=[],
                                        description=html_to_text(j.get("description", "") + j.get("requirements", "")),
                                        posted=_iso(j.get("published_at")),
                                        work_mode="remote" if j.get("remote") else "hybrid" if j.get("hybrid")
                                        else "onsite" if j.get("on_site") else "",
                                        contract_type=contract_hint(j.get("employment_type_code"))))
        except Exception as e:
            print(f"    {name} : échec ({e})")
    return jobs


def _in_morocco(loc: str) -> bool:
    l = loc.lower()
    return "morocco" in l or "maroc" in l or any(c.lower() in l for c in MA_CITIES)


def dreamjob_company(title: str) -> str:
    """Nom d'entreprise dans un titre d'article DreamJob.
    "11 offres … chez ALTEN Maroc à Rabat" -> "ALTEN Maroc" ;
    "IT Sourcers juniors: Inetum recrute à Casablanca…" -> "Inetum" ;
    "Le CMI renforce ses équipes…" -> "Le CMI"."""
    t = re.sub(r"\s+", " ", title).strip()
    m = re.search(r"\bchez ([^,:;]+?)(?: (?:à|au|aux|en|pour|dans|sur)\b|[,:;]|$)", t)
    if m:
        return m.group(1).strip()[:60]
    head = re.split(r"\s+(?:recrute|recrutent|embauche|embauchent|lance|renforce|cherche|ouvre|offre|annonce|propose)\b",
                    t, maxsplit=1)
    if len(head) == 2:
        return head[0].split(":")[-1].strip()[:60] or "—"
    return "—"


def enrich(job: Job) -> Job:
    """Complète la description quand la liste n'en donne qu'un extrait (DreamJob) ou rien (SmartRecruiters)."""
    if job.uid.startswith("sr:") and not job.description:
        _, slug, pid = job.uid.split(":", 2)
        try:
            d = _get_json(f"https://api.smartrecruiters.com/v1/companies/{slug}/postings/{pid}")
            secs = (d.get("jobAd") or {}).get("sections") or {}
            job.description = "\n\n".join(
                f"{s.get('title', '')}\n{html_to_text(s.get('text', ''))}"
                for k in ("companyDescription", "jobDescription", "qualifications", "additionalInformation")
                if (s := secs.get(k)) and s.get("text"))
            job.url = d.get("postingUrl") or d.get("applyUrl") or job.url
        except Exception:
            pass
        return job
    if job.source != "DreamJob.ma":
        return job
    try:
        raw = _get_text(job.url)
    except Exception:
        return job
    m = re.search(r'<div class="entry-content[^"]*"[^>]*>(.*?)</article>', raw, re.S)
    if not m:
        return job
    body = re.sub(r"<(script|style|aside|form|figure|nav)\b.*?</\1>", "", m.group(1), flags=re.S | re.I)
    text = html_to_text(body)
    text = re.split(r"\n(?:Partager|Lire Aussi)", text)[0].strip()
    if len(text) > len(job.description):
        job.description = text
    return job


def _rfc822(s: str | None) -> datetime | None:
    from email.utils import parsedate_to_datetime
    try:
        return parsedate_to_datetime(s) if s else None
    except (TypeError, ValueError):
        return None


def fetch_all(cfg: dict, favorites: list[dict] | None = None) -> list[Job]:
    s = cfg["search"]
    fav_sites = [f for f in (favorites or []) if f.get("ats") and f.get("slug")]
    fav_slugs = {(f["ats"], f["slug"]) for f in fav_sites}
    others = [c for c in cfg.get("companies", []) if (c["ats"], c["slug"]) not in fav_slugs]
    fetchers = [
        ("★ Favoris", lambda: fetch_companies(fav_sites)),
        ("DreamJob", lambda: fetch_dreamjob(s["dreamjob_feeds"])),
        ("Entreprises", lambda: fetch_companies(others)),
        ("Himalayas", lambda: fetch_himalayas(s["himalayas_queries"], s["himalayas_pages"])),
        ("Jobicy", lambda: fetch_jobicy(s["jobicy_industries"])),
        ("Remotive", lambda: fetch_remotive(s["remotive_categories"])),
        ("Arbeitnow", lambda: fetch_arbeitnow(s["arbeitnow_pages"])),
        ("Remote OK", fetch_remoteok),
    ]
    from . import gas
    if gas.configured(cfg):   # alertes LinkedIn / Indeed / Rekrute / Emploi.ma reçues par email
        from .alerts import fetch_alerts
        fetchers.insert(1, ("Alertes email", lambda: fetch_alerts(cfg, cfg["search"].get("alert_days", 3))))
    all_jobs: dict[str, Job] = {}
    for name, fn in fetchers:
        try:
            got = fn()
            print(f"  {name:<10} {len(got):>4} offres")
            for j in got:
                # même offre publiée deux fois / sur deux sites : on garde la première
                all_jobs.setdefault(_dedup_key(j), j)
        except Exception as e:  # une source en panne ne doit pas bloquer les autres
            print(f"  {name:<10} ÉCHEC : {e}")
    return list(all_jobs.values())


def _dedup_key(j: Job) -> str:
    """'Senior DevOp's Engineer' et 'Senior DevOps Engineer' chez Juakali -> même clé."""
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())
    return f"{norm(j.company)}|{norm(j.title)}"
