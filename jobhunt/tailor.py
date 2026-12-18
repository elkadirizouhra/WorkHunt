"""Scoring des offres contre le CV, puis adaptation du CV + lettre pour les meilleures."""
from __future__ import annotations

import json

from .llm import ask
from .sources import Job

DESC_LIMIT_SCORE = 2500   # caractères de description envoyés pour le scoring
DESC_LIMIT_TAILOR = 8000

SCORE_SYSTEM = """Tu es un recruteur tech exigeant. On te donne un CV et une liste d'offres.
Pour chaque offre, note de 0 à 100 l'adéquation RÉELLE du profil :
compétences techniques demandées vs présentes, niveau de séniorité, langues,
contraintes de localisation / fuseau horaire / permis de travail pour un profil basé au Maroc
(les postes sur site au Maroc sont accessibles).
Extrais aussi years_required : le nombre MINIMUM d'années d'expérience exigé par l'offre
(fourchette "3-5 ans" -> 3 ; "5+ years" -> 5 ; "senior" sans chiffre -> null ; rien d'indiqué -> null).
Si l'annonce regroupe PLUSIEURS postes, évalue le poste le plus adapté au profil, donne son
years_required, et nomme ce poste au début du verdict.
L'ancienneté de l'entreprise ("présent depuis 20 ans") n'est pas une exigence.
Extrais aussi work_mode en LISANT l'offre : "remote" (100 % à distance), "hybrid" (quelques jours
au bureau, télétravail partiel), "onsite" (présentiel, sur site, chez le client) ou "unknown" si
l'offre ne dit rien. "cloud hybride" / "hybrid cloud" est une techno, pas un mode de travail.
Un séminaire ou un entretien sur place ne rend pas un poste remote "onsite".
Extrais aussi contract_type : "cdi" (CDI, poste salarié permanent, "full-time employee"), "cdd" (durée
déterminée), "freelance" (contractor, mission indépendante, B2B, portage), "parttime" (temps partiel),
"stage" (stage, alternance), "interim", ou "unknown" si l'offre ne le dit pas. "CDD pouvant évoluer
en CDI" = "cdd". Un "smart contract" ou la "gestion de contrats" ne disent rien du contrat.
Sois strict : 80+ = candidature très solide, 60-79 = plausible, <60 = peu de chances.
Réponds uniquement via le schéma JSON."""

SCORE_SCHEMA = {
    "type": "object",
    "properties": {
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "uid": {"type": "string"},
                    "score": {"type": "integer", "minimum": 0, "maximum": 100},
                    "matched": {"type": "array", "items": {"type": "string"}},
                    "missing": {"type": "array", "items": {"type": "string"}},
                    "verdict": {"type": "string", "description": "1 phrase en français"},
                    "years_required": {"type": ["integer", "null"],
                                       "description": "Années d'expérience minimum exigées, null si non précisé"},
                    "work_mode": {"type": "string", "enum": ["remote", "hybrid", "onsite", "unknown"]},
                    "contract_type": {"type": "string",
                                      "enum": ["cdi", "cdd", "freelance", "parttime", "stage", "interim", "unknown"]},
                },
                "required": ["uid", "score", "matched", "missing", "verdict", "years_required", "work_mode",
                             "contract_type"],
            },
        }
    },
    "required": ["results"],
}

TAILOR_SYSTEM = """Tu adaptes un CV à une offre d'emploi précise, puis tu rédiges une lettre de motivation courte.

RÈGLES ABSOLUES (honnêteté) :
- N'invente RIEN : aucune compétence, techno, certification, diplôme, employeur, date, chiffre
  ou responsabilité qui n'apparaît pas dans le CV maître.
- Tu peux : réordonner les sections et les points, reformuler avec le vocabulaire de l'offre
  quand c'est la même chose, mettre en avant ce qui est pertinent, raccourcir ce qui ne l'est pas,
  réécrire le résumé / titre de profil.
- Si une compétence demandée manque, ne la mets pas dans le CV ; mentionne-la dans "gaps".

ADAPTATION MÉTIER (aussi importante que les technos) :
1. Identifie le secteur et les enjeux métier de l'ENTREPRISE (d'après l'offre et ce que tu sais d'elle :
   ex. LabelVie = grande distribution / retail au Maroc → magasins, multi-sites, supply chain,
   stocks, équipes terrain, back-office commercial, forte volumétrie). Résume-le dans "business_focus".
2. Parmi les applications EN PRODUCTION du CV maître, choisis celles qui parlent le plus à ce métier
   (même si leur techno diffère de l'offre) et mets-les EN PREMIER, avec leur impact métier
   (utilisateurs, sites, processus remplacés) formulé dans le vocabulaire du secteur, sans rien inventer.
3. Un projet pertinent noyé dans une ligne fourre-tout (ex. « Other projects ») doit devenir sa propre
   puce, avec seulement ce que le CV maître en dit.
4. Liste dans "keep" les noms EXACTS des projets / puces qui portent cette adaptation métier :
   ils ne devront jamais être supprimés si le CV doit être raccourci.
5. Le titre de profil et le résumé combinent métier + technos (ex. applications métier multi-sites
   en production + stack de l'offre que le CV possède).

ADAPTATION TECHNIQUE (en même temps que le métier) :
6. Repère les technologies demandées par l'offre que le CV maître possède VRAIMENT (ex. React, React Native,
   Node.js/Express, API REST, tests automatisés, CI/CD, Azure via Entra ID / Document Intelligence…).
7. Ordre des projets : d'abord ceux qui combinent métier de l'entreprise ET technos de l'offre, puis
   métier seul ou technos seules, le reste en dernier ou retiré.
8. Dans chaque projet : cite nommément dans la description (sans gras) les technos de l'offre qu'il utilise, et
   mets-les EN TÊTE de sa ligne de technos en italique (les autres après, ou retirées si la place manque).
9. N'attribue une techno à un projet QUE si le CV maître l'associe à ce projet. Une ligne de technos
   commune à plusieurs projets (ex. « Other projects ») ne dit pas quel projet utilise quoi : garde-la
   commune, ne la répartis pas.
10. Compétences : catégories et éléments triés par pertinence pour l'offre (technos demandées d'abord).
13. Le titre sous le nom ne contient jamais « · » (c'est le séparateur des contacts) : sépare les technos par des virgules. Style professionnel : gras réservé aux noms de projets et aux chiffres clés, pas aux technos.
12. Ne répète jamais le titre d'un projet dans sa description : la description apporte ce que fait l'application, pour qui, avec quoi.
11. Ajoute aussi à "keep" les projets qui portent les technos clés de l'offre.

FORMAT :
- Le CV et la lettre sont dans la LANGUE DE L'OFFRE (anglais si l'offre est en anglais).
- cv_markdown : Markdown propre. "# Nom" en premier, ligne de contact juste après,
  puis des sections "## ...". UNE SEULE PAGE A4, impérativement : environ 480 mots maximum.
  Pour tenir, garde les expériences et projets les plus pertinents pour l'offre, 2 à 4 puces
  courtes chacun, et raccourcis ou retire ce qui ne sert pas cette candidature.
- GARDE EXACTEMENT LA STRUCTURE MARKDOWN DU CV MAÎTRE (elle produit la mise en page du CV LaTeX) :
  expériences ET formations en titres "### Poste — Organisation, Lieu (Dates)" (jamais en puces),
  projets en puces "- **Projet** – description" suivies de la ligne de technos en italique indentée,
  compétences en puces "- **Catégorie:** éléments" avec des noms de catégorie COURTS (≤ 18 caractères),
  traduits si besoin mais sans en inventer de longs.
- cover_letter : 150-250 mots, concrète, cite 2-3 éléments réels du CV liés à l'offre.
  Pas de formules creuses.
- changes : liste des modifications faites vs le CV maître (en français), pour relecture.
- Si l'annonce regroupe plusieurs postes, cible le poste le plus adapté au profil (voir l'analyse)."""

TAILOR_SCHEMA = {
    "type": "object",
    "properties": {
        "cv_markdown": {"type": "string"},
        "cover_letter": {"type": "string"},
        "email_subject": {"type": "string", "description": "Objet d'email de candidature"},
        "changes": {"type": "array", "items": {"type": "string"}},
        "gaps": {"type": "array", "items": {"type": "string"},
                 "description": "Exigences de l'offre absentes du CV"},
        "business_focus": {"type": "string",
                           "description": "Secteur et enjeux métier de l'entreprise, et projets mis en avant pour y répondre"},
        "keep": {"type": "array", "items": {"type": "string"},
                 "description": "Noms exacts des projets / puces à ne jamais supprimer (adaptation métier)"},
    },
    "required": ["cv_markdown", "cover_letter", "email_subject", "changes", "gaps", "business_focus", "keep"],
}


def _job_block(job: Job, limit: int) -> str:
    return (f"uid: {job.uid}\nTitre: {job.title}\nEntreprise: {job.company}\n"
            f"Localisation: {job.location or 'non précisée'}\nTags: {', '.join(job.tags)}\n"
            f"Mode de travail détecté automatiquement (à vérifier) : {job.work_mode or 'non précisé'}\n"
            f"Contrat détecté automatiquement (à vérifier) : {job.contract_type or 'non précisé'}\n"
            f"Description:\n{job.description[:limit]}")


def score_jobs(cv: str, jobs: list[Job], cfg: dict) -> dict[str, dict]:
    """Retourne {uid: {score, matched, missing, verdict}}."""
    ai = cfg["ai"]
    size = ai["score_batch_size"]
    results: dict[str, dict] = {}
    for i in range(0, len(jobs), size):
        batch = jobs[i:i + size]
        print(f"  scoring {i + 1}-{i + len(batch)} / {len(jobs)}…")
        prompt = ("<cv>\n" + cv + "\n</cv>\n\n<offres>\n"
                  + "\n\n---\n\n".join(_job_block(j, DESC_LIMIT_SCORE) for j in batch)
                  + "\n</offres>\n\nNote chaque offre (reprends exactement chaque uid).")
        try:
            out = ask(prompt, SCORE_SCHEMA, ai["model_score"], SCORE_SYSTEM)
        except Exception as e:
            print(f"    lot ignoré : {e}")
            continue
        for r in out["results"]:
            results[r["uid"]] = r
    return results


SHORTEN_SYSTEM = """Tu raccourcis un CV en Markdown pour qu'il tienne sur UNE page A4.
Tu peux UNIQUEMENT : supprimer des puces, des projets ou des lignes peu pertinents pour l'offre,
condenser une formulation, fusionner deux puces qui disent la même chose.
Interdit : ajouter ou modifier un fait (compétence, techno, chiffre, date, employeur, diplôme).
Garde exactement la même structure Markdown (# Nom, ligne de contact, ## sections, ### entrées,
puces de projets avec leur ligne de technos en italique, "- **Catégorie:** …") et la langue du CV.
Supprime en priorité ce qui sert le moins l'offre visée ET le métier de l'entreprise.
Ne supprime JAMAIS les éléments listés dans <a_garder> : ils portent l'adaptation au métier de
l'entreprise et aux technos de l'offre. Raccourcis plutôt les autres puces, le résumé, les compétences
secondaires. Garde en tête des lignes de technos les technologies demandées par l'offre."""

SHORTEN_SCHEMA = {
    "type": "object",
    "properties": {"cv_markdown": {"type": "string"},
                   "removed": {"type": "array", "items": {"type": "string"},
                               "description": "Ce qui a été retiré ou condensé (en français)"}},
    "required": ["cv_markdown", "removed"],
}


def shorten(cv_md: str, job: Job, overflow: float, cfg: dict, keep: list[str] | None = None,
            focus: str = "") -> dict:
    """overflow : part du contenu en trop (0.15 = environ 15 % à retirer)."""
    pct = max(8, round(overflow * 100) + 5)
    prompt = (f"<offre>\n{job.title} — {job.company}\n{job.description[:2000]}\n</offre>\n\n"
              + (f"<metier_entreprise>\n{focus}\n</metier_entreprise>\n\n" if focus else "")
              + (f"<a_garder>\n" + "\n".join(f"- {k}" for k in keep) + "\n</a_garder>\n\n" if keep else "")
              +
              f"<cv>\n{cv_md}\n</cv>\n\nCe CV dépasse une page dans son style imposé (la mise en page ne doit pas changer). "
              f"Retire environ {pct} % du texte.")
    return ask(prompt, SHORTEN_SCHEMA, cfg["ai"]["model_tailor"], SHORTEN_SYSTEM)


def tailor(cv: str, job: Job, analysis: dict, cfg: dict) -> dict:
    prompt = (f"<cv_maitre>\n{cv}\n</cv_maitre>\n\n<offre>\n{_job_block(job, DESC_LIMIT_TAILOR)}\n</offre>\n\n"
              f"<analyse_prealable>\n{json.dumps(analysis, ensure_ascii=False)}\n</analyse_prealable>\n\n"
              "Adapte le CV à cette offre et rédige la lettre.")
    return ask(prompt, TAILOR_SCHEMA, cfg["ai"]["model_tailor"], TAILOR_SYSTEM)
