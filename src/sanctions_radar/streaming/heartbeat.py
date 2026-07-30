"""Battement de coeur : prouver qu'une boucle avance, pas seulement qu'elle vit.

LE PROBLEME
-----------
Docker sait redemarrer un conteneur qui meurt. Il ne sait rien d'un conteneur
qui reste en vie sans rien faire — un consommateur bloque sur une lecture qui
ne rend jamais la main affiche `Up` exactement comme un consommateur sain.
C'est le mode de panne le plus penible a diagnostiquer : tout a l'air normal.

LA PARADE
---------
La boucle touche un fichier a chaque tour. Le controle de sante regarde l'age
de ce fichier : au-dela d'un seuil, le service est declare malade. On ne
verifie plus « le processus existe » mais « la boucle a tourne recemment »,
ce qui est la seule question interessante.

Le seuil doit rester large devant la cadence normale. Le producteur recoit une
transaction toutes les 511 ms en mediane (1 029 ms au 95e centile) ; un seuil
de 120 secondes ne peut pas se declencher a tort.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

# `/tmp` est en memoire dans le conteneur : ces ecritures ne touchent pas le
# disque de la machine et disparaissent avec le conteneur, ce qui est voulu.
REPERTOIRE = Path(os.getenv("HEARTBEAT_DIR", "/tmp"))

# Ecriture au plus une fois par seconde : sans cette borne, une boucle a
# 50 tours par seconde ecrirait 50 fois pour la meme information.
PERIODE_MINIMALE_S = 1.0

_dernier_battement: dict[str, float] = {}


def chemin(nom: str) -> Path:
    return REPERTOIRE / f"{nom}.heartbeat"


def battre(nom: str) -> None:
    """Signale que la boucle `nom` vient de faire un tour.

    N'echoue jamais : un probleme d'ecriture du fichier de sante ne doit pas
    arreter le criblage, qui est le travail utile.
    """
    maintenant = time.monotonic()
    if maintenant - _dernier_battement.get(nom, 0.0) < PERIODE_MINIMALE_S:
        return
    _dernier_battement[nom] = maintenant
    try:
        chemin(nom).write_text(str(time.time()), encoding="ascii")
    except OSError:
        pass


def est_vivant(nom: str, seuil_s: float) -> bool:
    """Vrai si la boucle a battu il y a moins de `seuil_s` secondes."""
    try:
        return (time.time() - chemin(nom).stat().st_mtime) < seuil_s
    except OSError:
        # Fichier absent : la boucle n'a pas encore demarre son premier tour.
        return False


def main() -> int:
    """Point d'entree du controle de sante Docker.

        python -m sanctions_radar.streaming.heartbeat criblage 120

    Code de sortie 0 si la boucle avance, 1 sinon.
    """
    if len(sys.argv) < 3:
        print("usage : heartbeat <nom> <seuil_secondes>", file=sys.stderr)
        return 2
    nom, seuil = sys.argv[1], float(sys.argv[2])
    if est_vivant(nom, seuil):
        return 0
    print(f"{nom} : aucun battement depuis plus de {seuil:.0f} s", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
