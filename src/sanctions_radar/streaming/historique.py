"""Recuperation de l'historique d'une adresse, avec repli sur une seconde source.

POURQUOI DEUX SOURCES — L'INCIDENT QUI L'A IMPOSE
--------------------------------------------------
Constat du 30/07/2026, en pleine verification. `mempool.space` a cesse de
repondre : delai depasse a 30 s, alors que le flux Bitcoin continuait de tourner
normalement (5,33 tx/s, aucune reconnexion) et que `blockchain.info` repondait
en 1 seconde. Ce n'etait donc ni le reseau de la machine, ni une panne generale.

Le rejeu n'avait qu'une source et aucun echec rapide : il parcourait
72 adresses candidates avec 45 s de delai chacune, soit **54 minutes** de
blocage silencieux. Le jour d'une soutenance, cela signifie une demonstration
qui ne demarre jamais et personne ne sait pourquoi.

Deux corrections, toutes deux tirees de l'incident :

1. **Un repli.** `blockchain.info/rawaddr` publie le meme historique, dans le
   format que le consommateur comprend deja nativement.
2. **Un echec rapide et bavard.** Delai ramene a 15 s, abandon apres trois
   echecs consecutifs, message qui nomme la source en cause.

CE QUE FOURNISSENT LES DEUX SOURCES
------------------------------------
| | `mempool.space` | `blockchain.info/rawaddr` |
|---|---|---|
| Format | Esplora (`vin`/`vout`) | natif (`inputs`/`out`) |
| Traduction necessaire | oui, voir `esplora.py` | non |
| Transactions par appel | jusqu'a 50 | jusqu'a 50 (parametre `limit`) |
| Confirmation | `status.confirmed` | presence de `block_height` |
"""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request

from .. import config
from .esplora import esplora_vers_blockchain_info

log = logging.getLogger(__name__)

# Delai court : une source qui ne repond pas en quinze secondes est une source
# en panne, pas une source lente. Mieux vaut basculer que patienter.
DELAI_S = 15
# Nombre d'echecs consecutifs, toutes sources confondues, au-dela duquel on
# renonce. Sans cette borne, le rejeu parcourt des dizaines d'adresses en
# accumulant des delais depasses, sans jamais rien dire d'utile.
MAX_ECHECS_CONSECUTIFS = 3


class HistoriqueIndisponible(RuntimeError):
    """Aucune source d'historique ne repond. Message destine a l'utilisateur."""


def _get_json(url: str):
    requete = urllib.request.Request(url, headers={"User-Agent": config.USER_AGENT})
    with urllib.request.urlopen(requete, timeout=DELAI_S) as reponse:
        return json.loads(reponse.read())


def normaliser_blockchain_info(tx: dict) -> dict:
    """Complete une transaction `rawaddr` avec les champs attendus en interne.

    Le format est deja celui du flux direct : `inputs[].prev_out.addr` et
    `out[].addr` sont en place. Il ne manque que l'etat de confirmation, qui se
    deduit de la presence d'une hauteur de bloc — une transaction du mempool
    n'en a pas.

    Fonction pure : testable sans reseau.
    """
    hauteur = tx.get("block_height")
    return {
        **tx,
        "hash": tx.get("hash"),
        "confirmee": hauteur is not None,
        "hauteur_bloc": hauteur,
    }


def _via_esplora(base: str):
    """Fabrique un lecteur pour n'importe quelle instance Esplora.

    Esplora est l'API de reference du projet Blockstream. Plusieurs instances
    publiques l'exposent avec des chemins identiques : en changer revient a
    changer une URL de base. C'est ce qui rend le repli bon marche.
    """
    def lire(adresse: str) -> list[dict]:
        donnees = _get_json(f"{base}/address/{adresse}/txs")
        if not isinstance(donnees, list):
            return []
        return [esplora_vers_blockchain_info(tx) for tx in donnees]
    return lire


def _via_blockchain_info(adresse: str) -> list[dict]:
    donnees = _get_json(f"{config.BLOCKCHAIN_INFO_API}/rawaddr/{adresse}?limit=50")
    if not isinstance(donnees, dict):
        return []
    return [normaliser_blockchain_info(tx) for tx in donnees.get("txs") or ()]


# Ordre d'essai, etabli par mesure le 30/07/2026 et non par preference :
#
# | Source            | Etat ce jour-la              | Format   |
# |-------------------|------------------------------|----------|
# | blockstream.info  | 25/25 appels, 2,88 s median  | Esplora  |
# | btcscan.org       | repond, meme sortie exacte   | Esplora  |
# | mempool.space     | **injoignable**, 10/10 echecs| Esplora  |
# | blockchain.info   | **429, Retry-After 86340 s** | natif    |
#
# Les deux dernieres restent dans la liste : leur indisponibilite du jour ne
# vaut pas condamnation, et le mecanisme de repli ne coute rien quand la
# premiere source repond.
SOURCES = (
    ("blockstream.info", _via_esplora(config.BLOCKSTREAM_API)),
    ("btcscan.org", _via_esplora(config.BTCSCAN_API)),
    ("mempool.space", _via_esplora(config.MEMPOOL_API)),
    ("blockchain.info", _via_blockchain_info),
)


class Recuperateur:
    """Interroge les sources d'historique et renonce vite quand rien ne repond.

    L'etat (compteur d'echecs) est porte par l'instance et non par un module :
    deux rejeux successifs ne doivent pas heriter des echecs l'un de l'autre.
    """

    def __init__(self, max_echecs: int = MAX_ECHECS_CONSECUTIFS):
        self.max_echecs = max_echecs
        self.echecs_consecutifs = 0
        self.derniere_erreur: str | None = None

    def transactions_de(self, adresse: str) -> tuple[list[dict], str | None]:
        """Renvoie (transactions normalisees, nom de la source qui a repondu).

        Leve `HistoriqueIndisponible` apres `max_echecs` echecs consecutifs :
        continuer a interroger des sources muettes ne fait que retarder le
        moment ou l'on dira a l'utilisateur ce qui se passe.
        """
        for nom, recuperer in SOURCES:
            try:
                transactions = recuperer(adresse)
            except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
                self.derniere_erreur = f"{nom} : {exc}"
                log.warning("historique indisponible via %s pour %s (%s)",
                            nom, adresse, exc)
                continue
            if transactions:
                self.echecs_consecutifs = 0
                return transactions, nom
            log.info("%s ne connait aucune transaction pour %s", nom, adresse)

        self.echecs_consecutifs += 1
        if self.echecs_consecutifs >= self.max_echecs:
            raise HistoriqueIndisponible(
                f"aucune source d'historique ne repond apres "
                f"{self.echecs_consecutifs} tentatives. Derniere erreur : "
                f"{self.derniere_erreur or 'aucune transaction renvoyee'}. "
                f"Sources essayees : {', '.join(nom for nom, _ in SOURCES)}."
            )
        return [], None
