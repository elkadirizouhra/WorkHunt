"""Appelle Claude via la CLI Claude Code (`claude -p`), avec sortie JSON validée.

Pas de clé API : on réutilise ton abonnement Claude Code. `--tools ""` retire
tous les outils (Claude ne peut ni lire ni écrire de fichiers ici) et
`--system-prompt` remplace le prompt système par défaut.
"""
from __future__ import annotations

import json
import os
import shutil
import signal
import subprocess
import time
from pathlib import Path

from . import DATA

CLAUDE = shutil.which("claude") or str(Path.home() / ".local/bin/claude")


class LLMError(RuntimeError):
    pass


def ask(prompt: str, schema: dict, model: str, system: str | None = None, timeout: int = 600,
        tools: str = "") -> dict:
    """tools="" : aucun outil. tools="WebSearch" : recherche web autorisée (rien d'autre)."""
    cmd = [
        CLAUDE, "-p",
        "--model", model,
        "--tools", tools,
        "--no-session-persistence",
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
    ]
    if system:
        cmd += ["--system-prompt", system]
    if tools:
        cmd += ["--allowedTools", tools]
    DATA.mkdir(exist_ok=True)
    # cwd=data/ : évite que la CLI charge un CLAUDE.md d'un autre dossier.
    # Session à part : en cas de dépassement on tue claude ET ses sous-processus.
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                         text=True, cwd=DATA, start_new_session=True)
    # Délai en heure murale (time.time) : sur macOS, l'horloge des timeouts Python s'arrête
    # pendant la veille, et un appel coupé par la mise en veille pouvait rester bloqué indéfiniment.
    deadline = time.time() + timeout
    pending_input = prompt
    while True:
        try:
            stdout, stderr = p.communicate(pending_input, timeout=10)
            break
        except subprocess.TimeoutExpired:
            pending_input = None   # l'entrée est déjà envoyée
            if time.time() > deadline:
                os.killpg(p.pid, signal.SIGKILL)
                p.communicate()
                raise LLMError(f"claude n'a pas répondu en {timeout // 60} min (réseau coupé, veille ?)")
    if p.returncode != 0:
        detail = (stderr.strip() or stdout.strip())[-500:] or "aucun message (réseau coupé ?)"
        raise LLMError(f"claude a échoué ({p.returncode}) : {detail}")
    try:
        out = json.loads(stdout)
    except json.JSONDecodeError as e:
        raise LLMError(f"Réponse illisible : {stdout[:300]}") from e
    if out.get("is_error") or out.get("structured_output") is None:
        raise LLMError(f"Pas de sortie structurée : {out.get('subtype')} {str(out.get('result'))[:300]}")
    return out["structured_output"]
