"""Envoi via Gmail (SMTP + mot de passe d'application stocké dans le Trousseau macOS)."""
from __future__ import annotations

import base64
import mimetypes
import smtplib
import subprocess
from email.message import EmailMessage
from pathlib import Path


def store_password(cfg: dict):
    """Demande le mot de passe d'application et le range dans le Trousseau (jamais en clair sur disque)."""
    m = cfg["mail"]
    print("Crée un mot de passe d'application : https://myaccount.google.com/apppasswords")
    print("(nécessite la validation en 2 étapes activée sur le compte Google)\n")
    # -w en dernier sans valeur => `security` le demande lui-même, il n'apparaît pas dans `ps`
    subprocess.run(["security", "add-generic-password", "-U", "-s", m["keychain_service"],
                    "-a", m["gmail_address"], "-w"], check=True)
    print("Mot de passe enregistré dans le Trousseau.")


def _password(cfg: dict) -> str:
    m = cfg["mail"]
    r = subprocess.run(["security", "find-generic-password", "-s", m["keychain_service"],
                        "-a", m["gmail_address"], "-w"], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError("Mot de passe Gmail introuvable : lance d'abord `jobhunt setup-gmail`.")
    return r.stdout.strip().replace(" ", "")


def send(cfg: dict, subject: str, body: str, attachments: list[Path]):
    """Envoie à soi-même : via le script Google si configuré (réseaux qui bloquent SMTP), sinon SMTP."""
    from . import gas
    if gas.configured(cfg):
        files = [{"name": p.name, "mime": mimetypes.guess_type(p.name)[0] or "application/octet-stream",
                  "data": base64.b64encode(p.read_bytes()).decode()} for p in attachments]
        gas.call(cfg, "send", subject=subject, body=body, attachments=files, timeout=180)
        return
    m = cfg["mail"]
    msg = EmailMessage()
    msg["From"] = m["gmail_address"]
    msg["To"] = m["send_to"] or m["gmail_address"]
    msg["Subject"] = subject
    msg.set_content(body)
    for p in attachments:
        ctype, _ = mimetypes.guess_type(p.name)
        maintype, subtype = (ctype or "application/octet-stream").split("/", 1)
        msg.add_attachment(p.read_bytes(), maintype=maintype, subtype=subtype, filename=p.name)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=60) as s:
        s.login(m["gmail_address"], _password(cfg))
        s.send_message(msg)
