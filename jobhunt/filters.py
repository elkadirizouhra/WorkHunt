"""Pré-filtre gratuit (sans IA) : décide quelles offres méritent d'être scorées par Claude.

Chaque offre gardée ici coûte un passage dans le scoring IA ; chaque offre écartée
est mémorisée comme "filtered" et ne sera plus jamais revue.
"""
from __future__ import annotations

import re

from .sources import Job, contract_hint


def prefilter(job: Job, cfg: dict) -> bool:
    """True si l'offre doit passer au scoring IA.

    Disponible :
      job.title, job.location, job.tags, job.age_days (float)
      job.haystack  -> titre + tags + description, en minuscules
      cfg["search"]["keywords"], ["exclude_title"], ["locations_ok"], ["locations_blocked"], ["max_age_days"]
    """
    s = cfg["search"]
    title = job.title.lower()
    loc = job.location.lower().strip()

    # 1. Fraîcheur (le test le moins cher) ; les sites carrière gardent leurs offres ouvertes plus longtemps
    max_age = s["max_age_days_companies"] if "site carrière" in job.source else s["max_age_days"]
    if max_age and job.age_days > max_age:   # 0 = pas de limite
        return False

    # 2. Titre exclu (séniorité inadaptée, stage, vente…)
    if any(_word(w.strip(), title) for w in s["exclude_title"]):
        return False

    # 3. Localisation (sauf alertes email : le lieu a été choisi en créant l'alerte)
    if "alerte email" not in job.source and not location_ok(loc, s):
        return False

    # 4. Expérience exigée (si clairement écrite) : au-delà du maximum, on écarte
    need = years_required(f"{job.title}\n{job.description}", multi=is_multi_post(job))
    if need is not None and need > s["max_years_experience"]:
        return False

    # 5. Mode de travail (remote / hybride / présentiel), seulement s'il est clairement écrit :
    #    une offre muette sera réexaminée après lecture complète et passage de l'IA
    mode = work_mode(job)
    if mode and mode not in s.get("work_modes", WORK_MODES):
        return False

    # 6. Type de contrat (CDI, CDD, freelance…), seulement s'il est clairement écrit
    ct = contract_type(job)
    if ct and ct not in s.get("contract_types", CONTRACT_TYPES):
        return False

    # 7. Mots-clés : dans le titre ou les tags (la description seule donne trop de faux positifs)
    head = f"{title} {' '.join(job.tags).lower()}"
    return any(re.search(r"\b" + re.escape(k), head) for k in s["keywords"])


def _word(w: str, text: str) -> bool:
    """Mot entier : 'intern' ne matche pas 'international'."""
    return bool(re.search(r"\b" + re.escape(w) + r"\b", text))


def location_ok(loc: str, s: dict) -> bool:
    """1) un terme accepté gagne toujours ; 2) un terme bloqué rejette ;
    3) sinon on accepte seulement si la localisation est vide / juste "remote"."""
    if any(_word(w, loc) for w in s["locations_ok"]):
        return True
    if any(_word(w, loc) for w in s["locations_blocked"]):
        return False
    return not re.sub(r"\b(remote|job|fully|100%)\b|[^a-z]", "", loc)


# "5+ years of experience", "at least 4 years", "minimum 5 ans", "3 à 5 ans d'expérience",
# "justifiant de 4 ans d'expérience", "Bac+5 avec 5 ans"... Pour une fourchette, on garde le minimum.
_N = r"(\d{1,2})\s*(?:\+|plus)?\s*(?:(?:-|–|à|to|a)\s*\d{1,2}\s*)?"
_YEARS_PATTERNS = [
    _N + r"(?:years?|yrs?)\b[^.\n\d]{0,50}?\b(?:experience|exp)\b",
    r"(?:at least|minimum(?: of)?|min\.?)\s+" + _N + r"(?:years?|yrs?)\b",
    _N + r"ans?\b[^.\n\d]{0,40}?\b(?:d[’'`]\s*)?exp[ée]rience",
    r"(?:au moins|minimum(?: de)?)\s+" + _N + r"ans?\b",
    r"exp[ée]rience\s*[:\-–]?\s*(?:de\s+|d[’'`]\s*)?(?:au moins\s+|minimum\s+)?" + _N + r"ans?\b",
    r"experience\s*[:\-–]?\s*(?:of\s+)?(?:at least\s+)?" + _N + r"(?:years?|yrs?)\b",
]
_YEARS_RE = [re.compile(p, re.I) for p in _YEARS_PATTERNS]


def years_required(text: str, multi: bool = False) -> int | None:
    """Années d'expérience exigées trouvées dans le texte, ou None.

    Offre unique : le plus grand des minimums ("2 ans en Java et 5 ans en dev" -> 5).
    Article multi-postes (multi=True) : le plus petit, c.-à-d. le poste le plus accessible.
    Les valeurs > 12 sont ignorées (ancienneté de l'entreprise, dates…).
    """
    found = [int(m.group(1)) for rx in _YEARS_RE for m in rx.finditer(text)]
    found = [n for n in found if 0 < n <= 12]
    if not found:
        return None
    return min(found) if multi else max(found)


def is_multi_post(job: Job) -> bool:
    """Les articles DreamJob regroupent souvent plusieurs postes."""
    return job.source == "DreamJob.ma"


# ------------------------------------------------------------------ mode de travail : remote / hybride / présentiel
WORK_MODES = ("remote", "hybrid", "onsite", "unknown")
REMOTE_BOARDS = {"Remotive", "Remote OK", "Jobicy", "Himalayas", "Arbeitnow"}   # ne publient que du télétravail

_HYBRID_RE = re.compile(
    r"\bhybrid\b(?!\s+(?:cloud|apps?|mobile|application|environment|infrastructure|architecture|multi|it\b|integration))"
    r"|(?<!cloud )(?<!mobile )(?<!application )(?<!applications )(?<!infrastructure )(?<!architecture )"
    r"(?<!environnement )(?<!solution )(?<!solutions )(?<!multicloud )\bhybride\b(?!\s+(?:cloud|mobile|applications?|infrastructure))"
    r"|t[ée]l[ée]travail\s+(?:partiel|occasionnel|possible\s+\d)"
    r"|\bpartial(?:ly)?\s+remote|\bflex(?:ible)?\s+(?:remote|work(?:ing)?\s+model)"
    r"|\d\s*(?:jours?|days?)\s*(?:par semaine\s*|per week\s*|a week\s*)?(?:de |of |en |in )?"
    r"(?:t[ée]l[ée]travail|remote|on[- ]?site|in[- ]office|au bureau|sur site|pr[ée]sentiel|at the office)"
    r"|(?:t[ée]l[ée]travail|remote|on[- ]?site|pr[ée]sentiel)\s*:?\s*\d\s*(?:jours?|days?)", re.I)
_REMOTE_STRONG_RE = re.compile(
    r"t[ée]l[ée]travail\s*(?:à\s*)?100\s*%|fully[- ]remote|full[- ]remote|100\s*%\s*(?:remote|t[ée]l[ée]travail|à distance)|remote[- ]first"
    r"|t[ée]l[ée]travail\s+(?:complet|total|int[ée]gral)|enti[èe]rement\s+(?:à distance|en t[ée]l[ée]travail)"
    r"|\bwork\s+from\s+(?:home|anywhere)\b|\bremote[- ]only\b", re.I)
_ONSITE_RE = re.compile(
    r"\bon[- ]?site\b|\bonsite\b|pr[ée]sentiel|\bsur site\b|\bin[- ]office\b|office[- ]based|\bin[- ]person\b"
    r"|\bno\s+remote\b|\bnot\s+remote\b|pas de t[ée]l[ée]travail|\bau bureau\b|dans nos locaux", re.I)
_REMOTE_WEAK_RE = re.compile(r"\bremote\b|t[ée]l[ée]travail|\bà distance\b|\bwfh\b", re.I)


def work_mode(job: Job) -> str | None:
    """Mode de travail lu dans l'offre : 'remote', 'hybrid', 'onsite', ou None si rien n'est dit.

    Ordre de confiance : champ structuré de l'ATS > titre + localisation > description.
    Dans un même texte, « hybride » l'emporte (une offre hybride parle à la fois de bureau et de remote),
    puis le télétravail explicite, puis le présentiel.
    """
    if job.work_mode in ("remote", "hybrid", "onsite"):
        return job.work_mode
    remote_board = job.source in REMOTE_BOARDS
    head = f"{job.title} | {job.location}"
    for text, is_head in ((head, True), (job.description, False)):
        if _HYBRID_RE.search(text):
            return "hybrid"
        if _REMOTE_STRONG_RE.search(text):
            return "remote"
        # sur les sites 100 % remote, "on-site" désigne un séminaire ou un entretien, pas le poste
        if not remote_board and _ONSITE_RE.search(text):
            return "onsite"
        if is_head and _REMOTE_WEAK_RE.search(text):
            return "remote"
    if remote_board:
        return "remote"
    if re.search(r"t[ée]l[ée]travail", job.description, re.I):
        return "hybrid"   # au Maroc, « télétravail » sans précision = quelques jours par semaine
    return None


# ------------------------------------------------------------------ type de contrat : CDI / CDD / freelance…
CONTRACT_TYPES = ("cdi", "cdd", "freelance", "parttime", "stage", "interim", "unknown")

# ordre = priorité quand plusieurs apparaissent : « CDD pouvant déboucher sur un CDI » -> CDD.
# Dans la DESCRIPTION, seules des formulations de contrat comptent : « projets réalisés en école, internship,
# freelance » décrit l'expérience demandée, pas le contrat proposé.
_STRONG = [
    ("stage", r"\bstage\s+(?:de|d['’]|pfe|conventionn|pr[ée]-embauche)\b|\boffre de stage\b|\ben stage\b|\balternance\b"
              r"|\binternship (?:position|program|role|opportunity)\b|\bthis (?:is an? )?internship\b"),
    ("interim", r"\bmission d['’]int[ée]rim\b|\ben int[ée]rim\b|\bcontrat (?:d['’])?int[ée]rim"),
    ("cdd", r"\bCDD\b|contrat [àa] dur[ée]e d[ée]termin[ée]e|\bfixed[- ]term\b|\btemporary (?:contract|position|role)\b"
            r"|\bcontrat de \d+\s*mois\b|\b\d+[- ]month (?:contract|fixed)\b"),
    ("freelance", r"\b(?:freelance|contract)\s+(?:role|position|basis|job|mission|opportunity|engagement)\b"
                  r"|\bcontract[- ]to[- ]hire\b|\bon a (?:contract|freelance) basis\b|\bB2B contract\b|\bportage salarial\b"
                  r"|\bTJM\b|\btaux journalier\b|\bindependent contractor\b|\bas an? (?:contractor|freelancer)\b|\b1099\b"),
    ("cdi", r"\bCDI\b|contrat [àa] dur[ée]e ind[ée]termin[ée]e|\bpermanent (?:position|contract|role|employment|job)\b"
            r"|\bunbefristet"),
    ("parttime", r"\bpart[- ]time (?:position|role|job|contract)\b|\b(?:à|a) temps partiel\b|\bmi[- ]temps\b"),
]
# dans le TITRE, un simple mot suffit
_TITLE_ONLY = [
    ("stage", r"\bstage\b|\bstagiaires?\b|\binternships?\b|\bintern\b|\balternan"),
    ("interim", r"\bint[ée]rim"),
    ("freelance", r"\bfree[- ]?lance|\bcontractors?\b|\(contract\)|\bcontract\b(?=\s*[)\]|-])"),
    ("parttime", r"\bpart[- ]time\b|\btemps partiel\b"),
]
_STRONG_RES = [(k, re.compile(rx, re.I)) for k, rx in _STRONG]
_TITLE_RES = [(k, re.compile(rx, re.I)) for k, rx in _TITLE_ONLY]
_FIELD_RE = re.compile(r"(?:type de contrat|contrat|contract type|type of contract|employment type|job type)\s*[:\-–]\s*"
                       r"([^\n.;,]{2,40})", re.I)
_FR_FIELD = {"cdi": "cdi", "cdd": "cdd", "intérim": "interim", "interim": "interim", "stage": "stage",
             "alternance": "stage", "freelance": "freelance", "temps partiel": "parttime", "anapec": "stage"}


def _field_value(v: str) -> str:
    v = v.lower()
    return next((k for w, k in _FR_FIELD.items() if re.search(r"\b" + w + r"\b", v)), "") or contract_hint(v)


def _contract_in(text: str, title: bool = False) -> str | None:
    """Premier type trouvé (par priorité) ; None si rien."""
    found = _contract_all(text, title)
    return found[0] if found else None


def _contract_all(text: str, title: bool = False) -> list[str]:
    """Tous les types mentionnés, par ordre de priorité."""
    kinds = {_field_value(m.group(1)) for m in _FIELD_RE.finditer(text)} - {""}
    kinds |= {k for k, rx in _STRONG_RES + (_TITLE_RES if title else []) if rx.search(text)}
    order = [k for k, _ in _STRONG]
    return sorted(kinds, key=order.index)


def contract_type(job: Job) -> str | None:
    """Type de contrat lu dans l'offre, ou None si rien n'est dit.

    Ordre de confiance : titre > choix explicite de la source (freelance, CDD, temps partiel…)
    > description > « Full-time » de la source (= salarié, très probablement CDI).
    """
    if t := _contract_in(job.title, title=True):
        return t
    if job.contract_type and job.contract_type != "cdi":
        return job.contract_type
    found = _contract_all(job.description)
    if is_multi_post(job) and len(found) > 1:
        return None   # article multi-postes aux contrats différents : l'IA choisira celui du poste adapté
    if found:
        return found[0]
    return job.contract_type or None
