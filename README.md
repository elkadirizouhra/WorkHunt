# WorkHunt

Assistant personnel de recherche d'emploi, en local : il collecte chaque matin des offres d'informatique (Maroc et télétravail), les note par rapport à ton CV avec Claude, et prépare un CV LaTeX d'une page et une lettre adaptés aux offres que tu choisis.

Tout tourne sur ta machine. Aucun email n'est envoyé à un recruteur : le dossier t'est envoyé à toi-même, et c'est toi qui postules.

## Fonctionnalités

- **Sources** : DreamJob.ma (RSS), Himalayas, Remotive, Jobicy, Arbeitnow, sites carrière d'entreprises (SmartRecruiters, Greenhouse, Lever, Recruitee), et tes **alertes emploi reçues par email** (LinkedIn, Indeed, Rekrute, Emploi.ma).
- **Filtres** : années d'expérience demandées, mots exclus du titre, mode de travail (remote / hybride / présentiel) et type de contrat (CDI, CDD, freelance…), détectés en lisant l'offre.
- **Note de 0 à 100** pour chaque offre, avec les compétences qui correspondent et celles qui manquent.
- **CV adapté sur demande** : un clic sur « Adapter mon CV ». Le CV tient sur une page LaTeX, met en avant les projets proches du métier de l'entreprise et les technos de l'offre, et n'invente jamais rien. La lettre de motivation est générée en même temps.
- **Interface web locale** (http://127.0.0.1:8765) :
  - des onglets avec chacun leurs propres filtres (ville, mode, contrat, recherche) ;
  - des entreprises favorites et une liste noire ;
  - les employeurs IT par ville, avec une vérification sur le site officiel de chaque entreprise.

## Prérequis

- macOS : le Trousseau (`security`) sert à stocker les secrets.
- Python 3.12 ou plus récent.
- [Claude Code](https://claude.com/claude-code) (`claude`), connecté à ton compte.
- [pandoc](https://pandoc.org) et [tectonic](https://tectonic-typesetting.github.io) : `brew install pandoc tectonic`.
- Google Chrome : facultatif, sert de solution de repli pour générer le PDF.

## Installation

```sh
git clone https://github.com/elkadirizouhra/WorkHunt.git && cd WorkHunt
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp config.example.toml config.toml        # puis renseigne [mail] gmail_address
./jobhunt.sh init-cv ~/chemin/vers/ton_cv.pdf   # crée cv_master.md (ton CV de référence)
./jobhunt.sh ui                           # ouvre l'application
./jobhunt.sh run                          # lance une recherche
```

### Gmail (alertes emploi et envoi du dossier)

- **Si ton réseau autorise IMAP et SMTP** : lance `./jobhunt.sh setup-gmail`, puis colle un [mot de passe d'application](https://myaccount.google.com/apppasswords) Google.
- **Si ton réseau les bloque** (réseaux d'entreprise) : lance `./jobhunt.sh setup-google`. Cette commande installe un petit script Google Apps Script dans ton compte. Il ne peut **lire que les emails d'alerte emploi** et **n'envoie qu'à toi-même**.

Dans les deux cas, le secret reste dans le Trousseau macOS, jamais dans un fichier.

## Données personnelles et sécurité

Ces fichiers restent sur ta machine et sont exclus du dépôt par `.gitignore` :

| Fichier | Contenu |
|---|---|
| `config.toml` | ton adresse et tes réglages (modèle : `config.example.toml`) |
| `cv_master.md`, `cv/` | ton CV |
| `data/` | la base des offres, des notes, des favoris et de la liste noire |
| `output/` | les CV, lettres et PDF générés |

Aucun mot de passe, jeton ou URL secrète n'est écrit dans un fichier : tout est dans le Trousseau.

## Usage responsable

WorkHunt n'utilise que des API publiques, des flux RSS et tes propres emails. Il **ne lit jamais les pages** de LinkedIn, Indeed, Rekrute ou Emploi.ma, dont les conditions d'utilisation l'interdisent : pour ces sites, passe par leurs alertes email.
