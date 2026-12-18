#!/bin/zsh
# Lanceur : `jobhunt` (run), `jobhunt review`, `jobhunt init-cv ~/Downloads/cv.pdf`, ...
DIR="${0:A:h}"
cd "$DIR" && exec "$DIR/.venv/bin/python" -m jobhunt.cli "$@"
