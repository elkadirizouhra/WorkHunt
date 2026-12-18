"""Offres reçues par email : alertes emploi LinkedIn, Indeed, Rekrute, Emploi.ma.

Seul le contenu de l'email est utilisé (titre, entreprise, lieu, lien). Les pages des sites
ne sont jamais téléchargées : leurs conditions d'utilisation interdisent la lecture automatique.
Pour la description complète, l'utilisateur·rice ouvre l'offre (« Voir l'offre »).
"""
from __future__ import annotations

import html as htmllib
import re
from datetime import datetime
from html.parser import HTMLParser

from .sources import MA_CITIES, Job

# Liens d'offres reconnus : (plateforme, motif, URL canonique à partir de l'identifiant)
JOB_LINKS = [
    ("LinkedIn", re.compile(r"linkedin\.com/(?:comm/)?jobs/view/(?:[^/?\"'\s]*-)?(\d{6,})"),
     lambda m: f"https://www.linkedin.com/jobs/view/{m.group(1)}"),
    ("Indeed", re.compile(r"([a-z]{2}\.)?indeed\.com/[^\"'\s>]*?[?&](?:jk|vjk)=([0-9a-f]{16})"),
     lambda m: f"https://{m.group(1) or 'ma.'}indeed.com/viewjob?jk={m.group(2)}"),
    ("Rekrute", re.compile(r"rekrute\.com/(offre-emploi-[^\"'\s>?#]+?-(\d{4,})\.html)"),
     lambda m: f"https://www.rekrute.com/{m.group(1)}"),
    ("Emploi.ma", re.compile(r"emploi\.ma/(offre-emploi-maroc/[^\"'\s>?#]+?-(\d{4,}))"),
     lambda m: f"https://www.emploi.ma/{m.group(1)}"),
]
_NOISE = re.compile(r"^(voir|view|postuler|apply|easy apply|candidature simplifiée|see all|voir tout|"
                    r"offres d.emploi similaires.*|similar jobs.*|voir (?:les|toutes les) offres.*|publié.*|posted.*|"
                    r"nouveau|new|promoted|promu|actively recruiting|recrute activement|\d+ (?:candidat|applicant).*|"
                    r"il y a .*|\d+ (?:hours?|days?|jours?|heures?) ago|.*\bago|aujourd'hui|today)$", re.I)


class _Flow(HTMLParser):
    """Suite ordonnée de morceaux : ('text', str) et ('link', href, texte du lien)."""

    def __init__(self):
        super().__init__()
        self.items: list[tuple] = []
        self._href: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href, self._buf = dict(attrs).get("href") or "", []

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.items.append(("link", self._href, _clean(" ".join(self._buf))))
            self._href = None

    def handle_data(self, data):
        if self._href is not None:
            self._buf.append(data)
        elif (t := _clean(data)):
            self.items.append(("text", t))


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(s or "")).strip(" ·•|-–\u200c\u00a0")


def _job_link(href: str):
    href = htmllib.unescape(href)
    for platform, rx, canon in JOB_LINKS:
        if (m := rx.search(href)):
            return platform, m.group(m.lastindex), canon(m)
    return None


def parse_alert(msg: dict) -> list[Job]:
    """Offres contenues dans un email d'alerte ({from, subject, date, html})."""
    p = _Flow()
    p.feed(msg.get("html") or "")
    items = p.items
    posted = None
    try:
        posted = datetime.fromisoformat(msg["date"].replace("Z", "+00:00"))
    except (KeyError, ValueError):
        pass
    jobs: dict[str, Job] = {}
    for i, it in enumerate(items):
        if it[0] != "link" or not (hit := _job_link(it[1])):
            continue
        platform, jid, url = hit
        uid = f"alert-{platform.lower()}:{jid}"
        title = it[2]
        if uid in jobs:   # 2e lien vers la même offre (logo, bouton…)
            if jobs[uid].title or not title or _NOISE.match(title):
                continue
            del jobs[uid]   # le 1er lien était le logo, sans texte : c'est ce lien-ci (le titre) qui compte
        # textes qui suivent le lien, jusqu'au prochain lien d'offre : entreprise, lieu, extrait…
        after = []
        for nxt in items[i + 1:i + 14]:
            if nxt[0] == "link" and _job_link(nxt[1]):
                break
            t = nxt[2] if nxt[0] == "link" else nxt[1]
            if t and not _NOISE.match(t) and len(t) < 300:
                after.append(t)
        company, location, rest = _company_location(after, platform)
        jobs[uid] = Job(uid=uid, source=f"{platform} (alerte email)",
                        title=title if title and not _NOISE.match(title) else "",
                        company=company, url=url, location=location, tags=[],
                        description="\n".join(rest[:4]), posted=posted)
    return [j for j in jobs.values() if j.title]


def _company_location(after: list[str], platform: str = "") -> tuple[str, str, list[str]]:
    """« Entreprise · Ville, Pays » ou deux lignes séparées."""
    if not after:
        return "—", "", []
    first = after[0]
    if platform == "Indeed" and len(after) > 1:   # titre, entreprise, ville, salaire…, toujours dans cet ordre
        return first, after[1], after[2:]
    if " · " in first or " • " in first:
        parts = re.split(r"\s+[·•]\s+", first, maxsplit=1)
        return parts[0], parts[1], after[1:]
    loc_like = lambda s: bool(re.search(r"maroc|morocco|remote|télétravail|hybride|hybrid|sur site|on-site|"
                                        + "|".join(c.lower() for c in MA_CITIES), s, re.I))
    if len(after) > 1 and loc_like(after[1]):
        return first, after[1], after[2:]
    return first, "", after[1:]


def fetch_alerts(cfg: dict, days: int = 3) -> list[Job]:
    """Offres des alertes reçues ces derniers jours (via la passerelle Gmail)."""
    from . import gas
    out: dict[str, Job] = {}
    for msg in gas.call(cfg, "alerts", days=days, timeout=180)["messages"]:
        for j in parse_alert(msg):   # la même offre revient dans plusieurs alertes
            key = j.uid if j.uid in out else re.sub(r"\W", "", f"{j.company}|{j.title}".lower())
            out.setdefault(key, j)
    return list({j.uid: j for j in out.values()}.values())
