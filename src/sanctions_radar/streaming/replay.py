"""Rejeu de vraies transactions historiques d'adresses sanctionnees.

POURQUOI CE MODULE EXISTE — LE PROBLEME QU'IL FAUT REGARDER EN FACE
--------------------------------------------------------------------
Sur le flux direct seul, l'alerte ne se declenchera **jamais**. Les chiffres :

| Fait                                          | Valeur                |
|-----------------------------------------------|-----------------------|
| Adresses Bitcoin sanctionnees en base         | 568                   |
| Transactions Bitcoin par jour sur le reseau   | ~400 000              |
| Debit du flux gratuit qu'on consomme          | 2 a 3 par seconde     |
| Etat de ces adresses                          | gelees, saisies, ou abandonnees |

Ces adresses ne bougent quasiment plus : c'est precisement l'effet recherche
par une sanction. La probabilite qu'une transaction du mempool en touche une
pendant une soutenance de trente minutes est proche de zero. Une plateforme de
criblage qu'on ne peut pas voir alerter ne prouve rien.

CE QU'ON FAIT, ET CE QU'ON NE FAIT PAS
---------------------------------------
On **ne fabrique pas** de fausses transactions. On va chercher, via l'API
publique de mempool.space, les transactions **reellement inscrites dans la
blockchain** qui impliquent des adresses effectivement sanctionnees par l'OFAC,
et on les republie dans Kafka avec `origine: "rejeu"`.

Chaque alerte issue du rejeu porte ce marqueur en base. Une alerte de
demonstration ne peut donc jamais etre confondue avec une detection en direct.

Verifie le 29/07/2026 sur l'adresse `12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h`
(entite YAN, Xiaobing, programme SDNTK) : reponse HTTP 200 en 0,63 s,
47 transactions completes renvoyees.

FORMAT
------
mempool.space publie au format Esplora (`vin` / `vout`), blockchain.info au
format `inputs` / `out`. On traduit le premier vers le second pour que le
consommateur n'ait qu'un seul format a connaitre.
"""

from __future__ import annotations

import json
import logging
import time

from confluent_kafka import Producer

from .. import config
from .alerts import CONFIRMEE, NON_CONFIRMEE
from .esplora import esplora_vers_blockchain_info
from .historique import HistoriqueIndisponible, Recuperateur
from .producer import ORIGINE_REJEU, _producteur, creer_sujet_si_absent

__all__ = ["esplora_vers_blockchain_info", "rejouer", "adresses_a_rejouer",
           "HistoriqueIndisponible"]

log = logging.getLogger(__name__)


def adresses_a_rejouer(database, limite: int = 5) -> list[tuple[str, str]]:
    """Choisit des adresses surveillees qui ont reellement un historique.

    On privilegie celles rattachees a une entite nommee : une alerte qui affiche
    « LAZARUS GROUP » se defend mieux devant un jury qu'une suite de caracteres.
    """
    curseur = database[config.COLL_SILVER_WALLETS].find(
        {"chain": config.CHAINE_SURVEILLEE,
         "sources": "OFAC-SDN",
         "holders.0": {"$exists": True}},
        {"address": 1, "holders": 1, "_id": 0},
    ).limit(limite * 6)

    return [(d["address"], (d.get("holders") or ["inconnu"])[0]) for d in curseur]


def rejouer(database, nb_adresses: int = 3, tx_max_par_adresse: int = 10,
            bootstrap: str | None = None,
            producteur: Producer | None = None) -> dict:
    """Republie dans Kafka de vraies transactions d'adresses sanctionnees.

    Renvoie un compte rendu : adresses visitees, transactions publiees.
    """
    creer_sujet_si_absent(bootstrap)
    producteur = producteur or _producteur(bootstrap)

    publiees = 0
    retenues: list[dict] = []
    recuperateur = Recuperateur()
    candidates = adresses_a_rejouer(database, nb_adresses * 4)
    log.info("%d adresses candidates au rejeu", len(candidates))

    for adresse, detenteur in candidates:
        if len(retenues) >= nb_adresses:
            break
        # `HistoriqueIndisponible` remonte volontairement jusqu'a l'appelant :
        # quand plus aucune source ne repond, poursuivre la boucle ne ferait
        # qu'accumuler des delais depasses sans rien dire d'utile.
        historique, source = recuperateur.transactions_de(adresse)
        if not historique:
            continue

        log.info("rejeu de %s (%s) : %d transactions disponibles via %s",
                 adresse, detenteur, len(historique), source)
        retenues.append({"adresse": adresse, "detenteur": detenteur,
                         "transactions_disponibles": len(historique),
                         "source": source})

        for corps in historique[:tx_max_par_adresse]:
            enveloppe = {
                "recu_a": time.time(),
                "origine": ORIGINE_REJEU,
                "statut_confirmation": (CONFIRMEE if corps.get("confirmee")
                                        else NON_CONFIRMEE),
                "tx": corps,
            }
            producteur.produce(
                topic=config.KAFKA_TOPIC_TX,
                key=(corps.get("hash") or "").encode("utf-8"),
                value=json.dumps(enveloppe, separators=(",", ":")).encode("utf-8"),
            )
            publiees += 1
            producteur.poll(0)

        # L'API publique est gratuite : on ne la martele pas.
        time.sleep(1.0)

    restants = producteur.flush(timeout=30)
    if restants:
        log.warning("%d message(s) non livre(s)", restants)

    return {"adresses_rejouees": retenues, "transactions_publiees": publiees}
