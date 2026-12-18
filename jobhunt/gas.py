"""Passerelle Gmail via un script Google (Apps Script) : pour les réseaux qui bloquent IMAP/SMTP
mais laissent passer le web (HTTPS 443).

Le script tourne dans le compte Google de l'utilisateur·rice. Il ne fait que trois choses :
  - lire les emails d'ALERTE EMPLOI (expéditeurs fixés dans le script, pas choisis par l'appelant) ;
  - lister les adresses d'expéditeurs d'emploi (pour régler le lecteur, sans contenu) ;
  - envoyer un email à SOI-MÊME uniquement (jamais à une autre adresse).
Chaque appel doit fournir un secret aléatoire. URL + secret sont rangés dans le Trousseau macOS.
"""
from __future__ import annotations

import json
import secrets
import subprocess
import urllib.request

KEYCHAIN_SERVICE = "jobhunt-gas"

SCRIPT_TEMPLATE = r"""// JobHunt : passerelle Gmail. S'exécute dans TON compte Google.
// Lit UNIQUEMENT les emails d'alerte emploi ci-dessous, et n'envoie QU'À TOI-MÊME.
const SECRET = '%%SECRET%%';
const ALERT_SENDERS = [
  'jobalerts-noreply@linkedin.com', 'jobs-noreply@linkedin.com', 'jobs-listings@linkedin.com',
  'indeed.com', 'rekrute.com', 'emploi.ma',
];
const JOB_DOMAINS = ['linkedin.com', 'indeed.com', 'rekrute.com', 'emploi.ma'];

function doPost(e) {
  let req;
  try { req = JSON.parse(e.postData.contents); } catch (err) { return json_({ error: 'bad request' }); }
  if (!req || req.secret !== SECRET) return json_({ error: 'forbidden' });
  const me = Session.getEffectiveUser().getEmail();
  if (req.action === 'ping') return json_({ ok: true, email: me });
  if (req.action === 'alerts') return json_({ ok: true, messages: alerts_(Number(req.days) || 3) });
  if (req.action === 'senders') return json_({ ok: true, senders: senders_(Number(req.days) || 14) });
  if (req.action === 'send') { send_(me, req); return json_({ ok: true }); }
  return json_({ error: 'unknown action' });
}

function days_(d) { return Math.min(Math.max(Math.round(d), 1), 30); }

function alerts_(days) {
  const cutoff = Date.now() - days_(days) * 86400000;
  const q = 'from:(' + ALERT_SENDERS.join(' OR ') + ') newer_than:' + days_(days) + 'd';
  const out = [];
  GmailApp.search(q, 0, 40).forEach(function (t) {
    t.getMessages().forEach(function (m) {
      if (out.length >= 40 || m.getDate().getTime() < cutoff) return;
      const from = m.getFrom().toLowerCase();
      if (!ALERT_SENDERS.some(function (s) { return from.indexOf(s) >= 0; })) return;
      out.push({ id: m.getId(), from: m.getFrom(), subject: m.getSubject(),
                 date: m.getDate().toISOString(), html: m.getBody().slice(0, 250000) });
    });
  });
  return out;
}

// Adresses d'expéditeurs des sites d'emploi (sans objet ni contenu) : sert à régler le lecteur.
function senders_(days) {
  const q = 'from:(' + JOB_DOMAINS.join(' OR ') + ') newer_than:' + days_(days) + 'd';
  const count = {};
  GmailApp.search(q, 0, 100).forEach(function (t) {
    t.getMessages().forEach(function (m) {
      const f = (m.getFrom().match(/<([^>]+)>/) || [null, m.getFrom()])[1].toLowerCase();
      if (JOB_DOMAINS.some(function (d) { return f.indexOf(d) >= 0; })) count[f] = (count[f] || 0) + 1;
    });
  });
  return count;
}

function send_(me, req) {
  const atts = (req.attachments || []).map(function (a) {
    return Utilities.newBlob(Utilities.base64Decode(a.data), a.mime, a.name);
  });
  GmailApp.sendEmail(me, String(req.subject || '').slice(0, 250), String(req.body || ''),
                     { attachments: atts, name: 'JobHunt' });
}

function json_(o) {
  return ContentService.createTextOutput(JSON.stringify(o)).setMimeType(ContentService.MimeType.JSON);
}
"""


class GasError(RuntimeError):
    pass


def _keychain_account(cfg: dict) -> str:
    return cfg["mail"]["gmail_address"]


def load_creds(cfg: dict) -> dict | None:
    r = subprocess.run(["security", "find-generic-password", "-s", KEYCHAIN_SERVICE,
                        "-a", _keychain_account(cfg), "-w"], capture_output=True, text=True)
    if r.returncode != 0:
        return None
    try:
        return json.loads(r.stdout.strip())
    except json.JSONDecodeError:
        return None


def save_creds(cfg: dict, url: str, secret: str):
    """Écrit dans le Trousseau via `security -i` (stdin) : la valeur n'apparaît jamais dans `ps`."""
    value = json.dumps({"url": url, "secret": secret}).replace("'", "")
    cmd = (f"add-generic-password -U -s {KEYCHAIN_SERVICE} -a {_keychain_account(cfg)} "
           f"-l 'JobHunt passerelle Gmail' -w '{value}'\n")
    r = subprocess.run(["security", "-i"], input=cmd, capture_output=True, text=True)
    if r.returncode != 0 or "error" in (r.stderr + r.stdout).lower():
        raise GasError(f"Trousseau : {r.stderr.strip() or r.stdout.strip()}")


def configured(cfg: dict) -> bool:
    return load_creds(cfg) is not None


def call(cfg: dict, action: str, timeout: int = 120, **params) -> dict:
    creds = load_creds(cfg)
    if not creds:
        raise GasError("Passerelle Gmail non configurée : lance `jobhunt setup-google`.")
    body = json.dumps({"secret": creds["secret"], "action": action, **params}).encode()
    req = urllib.request.Request(creds["url"], data=body, headers={"Content-Type": "application/json"})
    # Apps Script répond par une redirection 302 vers le résultat : urllib la suit en GET, comme prévu.
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as e:
        raise GasError(f"Script Google : HTTP {e.code}") from e
    try:
        out = json.loads(raw)
    except json.JSONDecodeError as e:
        hint = ("le déploiement n'est pas accessible à « Tout le monde »"
                if "accounts.google.com" in raw or "<html" in raw.lower() else raw[:200])
        raise GasError(f"Réponse inattendue du script Google ({hint}).") from e
    if out.get("error"):
        raise GasError(f"Script Google : {out['error']}")
    return out


def setup(cfg: dict):
    """Génère le script (avec un secret neuf), le copie dans le presse-papiers, enregistre l'URL, teste."""
    secret = secrets.token_urlsafe(32)
    script = SCRIPT_TEMPLATE.replace("%%SECRET%%", secret)
    subprocess.run(["pbcopy"], input=script, text=True, check=True)
    print("""
Le script est copié dans ton presse-papiers. Il contient un secret neuf, ne le partage pas.

 1. Ouvre https://script.google.com, connecté·e avec ton compte Gmail, puis « Nouveau projet ».
 2. Efface le contenu de Code.gs, colle (Cmd+V), et nomme le projet « JobHunt ». Enregistre (Cmd+S).
 3. « Déployer » → « Nouveau déploiement » → roue dentée → « Application Web » :
      - Exécuter en tant que : Moi
      - Qui a accès : Tout le monde
    puis « Déployer ».
 4. Google demande l'autorisation : « Autoriser l'accès », choisis ton compte. Comme c'est TON script,
    non publié, Google affiche « application non validée » : « Paramètres avancés » →
    « Accéder à JobHunt (non sécurisé) » → « Autoriser ».
 5. Copie l'« URL de l'application Web » (elle finit par /exec) et colle-la ci-dessous.
""")
    url = input("URL de l'application Web : ").strip()
    if not (url.startswith("https://script.google.com/macros/s/") and url.rstrip("/").endswith("/exec")):
        raise SystemExit("URL inattendue : elle doit commencer par https://script.google.com/macros/s/ et finir par /exec")
    save_creds(cfg, url.rstrip("/"), secret)
    subprocess.run(["pbcopy"], input="", text=True)   # vide le presse-papiers (il contenait le secret)
    me = call(cfg, "ping")["email"]
    print(f"✓ Passerelle Gmail opérationnelle pour {me}.")
    if me.lower() != cfg["mail"]["gmail_address"].lower():
        print(f"  Attention : le script tourne sur {me}, alors que config.toml indique "
              f"{cfg['mail']['gmail_address']}.")
