"""Notification des dossiers d'alerte.

LE PROBLEME QUE CE MODULE RESOUD
---------------------------------
Avant lui, une alerte etait une ligne de journal et une ligne en base. Constat
sans appel : **si personne ne regarde, personne ne sait**. Un dispositif de
conformite qui exige qu'un humain consulte une base de donnees toutes les
heures n'est pas un dispositif de conformite.

DEUX CANAUX, ET POURQUOI DEUX
------------------------------
1. **Une file d'attente sur disque** (`.jsonl`, une ligne par dossier). C'est
   la methode la plus robuste qui existe : elle ne depend d'aucun service, elle
   survit a un redemarrage, et n'importe quel outil sait lire un fichier. C'est
   ainsi que les systemes bancaires deversent leurs alertes depuis trente ans.
2. **Un crochet HTTP** (webhook), **desactive par defaut**. Il n'est active que
   si `ALERTE_WEBHOOK` est defini. Le projet interdit toute dependance a un
   service externe : on fournit donc le raccordement sans l'imposer.

Deux canaux et non un seul parce qu'ils repondent a deux besoins differents :
le fichier garantit qu'aucune alerte n'est perdue, le crochet permet de
prevenir quelqu'un tout de suite. Aucun des deux ne remplace l'autre.

CE QUI N'EST PAS FAIT, ET POURQUOI
-----------------------------------
Pas de courriel, pas de SMS, pas de messagerie d'entreprise. Tous exigent un
service tiers, des identifiants dans le depot, et une connexion Internet — les
trois choses que le cahier des charges interdit.
"""

from __future__ import annotations

import json
import logging
import os
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .gravite import CRITIQUE, HAUTE, rang

log = logging.getLogger(__name__)

# Repertoire de la file d'attente. Monte en volume pour survivre au conteneur.
REPERTOIRE_FILE = Path(os.getenv("ALERTE_SPOOL_DIR", "/tmp/alertes"))
FICHIER_FILE = "dossiers.jsonl"

# Crochet HTTP, vide par defaut : aucun service externe n'est requis.
WEBHOOK = os.getenv("ALERTE_WEBHOOK", "").strip()

# Gravite minimale declenchant une notification. En dessous, le dossier est
# enregistre mais ne reveille personne — c'est la difference entre tracer et
# alerter.
GRAVITE_MINIMALE = os.getenv("ALERTE_GRAVITE_MINIMALE", HAUTE)

WEBHOOK_TIMEOUT_S = 5


@dataclass
class ResultatNotification:
    """Ce qui a reellement ete envoye, et ou."""

    fichier: bool = False
    webhook: bool = False
    ignoree_gravite: bool = False
    erreurs: list[str] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {"fichier": self.fichier, "webhook": self.webhook,
                "ignoree_gravite": self.ignoree_gravite,
                "erreurs": list(self.erreurs)}


def merite_notification(gravite: str, minimale: str | None = None) -> bool:
    """Ce dossier doit-il reveiller quelqu'un ?

    Fonction pure. Tout est trace en base ; seul ce qui depasse le seuil part
    en notification. Notifier chaque fait mineur est le plus sur moyen de faire
    ignorer les alertes graves.
    """
    return rang(gravite) <= rang(minimale or GRAVITE_MINIMALE)


def formater(dossier: dict) -> dict:
    """Message envoye aux canaux. Volontairement plat et court.

    On n'envoie pas le dossier entier : un message de notification doit tenir
    a l'ecran et dire quoi faire. Le detail reste en base.
    """
    return {
        "horodatage": datetime.now(timezone.utc).isoformat(),
        "dossier": dossier.get("dossier_id"),
        "gravite": dossier.get("gravite"),
        "entite": dossier.get("entite"),
        "alertes": dossier.get("nb_alertes"),
        "valeur_exposee_btc": round(
            (dossier.get("valeur_exposee_satoshi") or 0) / 1e8, 8),
        "derniere_transaction": dossier.get("derniere_transaction"),
        "adresses": (dossier.get("adresses") or [])[:5],
        "statut": dossier.get("statut"),
    }


def _vers_fichier(message: dict) -> None:
    REPERTOIRE_FILE.mkdir(parents=True, exist_ok=True)
    chemin = REPERTOIRE_FILE / FICHIER_FILE
    # Ajout en fin de fichier, une ligne JSON par dossier. Un consommateur
    # externe n'a qu'a suivre le fichier, comme un journal systeme.
    with chemin.open("a", encoding="utf-8") as fichier:
        fichier.write(json.dumps(message, ensure_ascii=False) + "\n")


def _vers_webhook(message: dict, url: str) -> None:
    corps = json.dumps(message, ensure_ascii=False).encode("utf-8")
    requete = urllib.request.Request(
        url, data=corps, method="POST",
        headers={"Content-Type": "application/json"})
    with urllib.request.urlopen(requete, timeout=WEBHOOK_TIMEOUT_S) as reponse:
        if reponse.status >= 400:
            raise RuntimeError(f"HTTP {reponse.status}")


def notifier(dossier: dict, webhook: str | None = None,
             gravite_minimale: str | None = None) -> ResultatNotification:
    """Envoie le dossier sur les canaux configures.

    N'echoue jamais : une notification perdue ne doit pas arreter le criblage,
    qui est le travail utile. Les echecs sont journalises et rendus dans le
    resultat.
    """
    resultat = ResultatNotification()
    gravite = dossier.get("gravite", "")

    if not merite_notification(gravite, gravite_minimale):
        resultat.ignoree_gravite = True
        return resultat

    message = formater(dossier)

    try:
        _vers_fichier(message)
        resultat.fichier = True
    except OSError as exc:
        resultat.erreurs.append(f"fichier : {exc}")
        log.error("ecriture de la file d'alerte impossible : %s", exc)

    cible = webhook if webhook is not None else WEBHOOK
    if cible:
        try:
            _vers_webhook(message, cible)
            resultat.webhook = True
        except (urllib.error.URLError, TimeoutError, OSError, RuntimeError) as exc:
            resultat.erreurs.append(f"webhook : {exc}")
            log.warning("crochet HTTP injoignable (%s) : %s", cible, exc)

    niveau = logging.CRITICAL if gravite == CRITIQUE else logging.WARNING
    log.log(niveau, "NOTIFICATION [%s] dossier %s | %s | %d alerte(s) | %.8f BTC",
            gravite.upper(), message["dossier"], message["entite"],
            message["alertes"], message["valeur_exposee_btc"])
    return resultat
