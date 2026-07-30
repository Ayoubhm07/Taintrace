"""Producteur : du flux Bitcoin vers le sujet Kafka `tx.raw`.

POURQUOI KAFKA ENTRE LES DEUX
------------------------------
Le debit mesure est de 2 a 3 transactions par seconde. Kafka en encaisse un
million. Ce n'est donc **pas** une question de debit, et il faut le dire pour
ne pas se faire reprendre a l'oral. Kafka repond a deux besoins precis :

1. **Decouplage.** Quand le consommateur de criblage plante ou qu'on le
   redemarre pour corriger une regle, le producteur continue d'ecrire. Rien
   n'est perdu : le consommateur reprend a l'offset ou il s'etait arrete. Avec
   une file en memoire, tout ce qui est arrive pendant la panne disparait.

2. **Rejeu.** On peut relire le meme segment autant de fois qu'on veut, avec un
   nouveau `group.id`. C'est ce qui rend la demonstration **reproductible** :
   deux executions donnent exactement le meme resultat.

Enlevez Kafka et vous perdez ces deux proprietes. C'est ce qui le justifie ici,
et rien d'autre.

L'ENVELOPPE
-----------
On n'ecrit pas la transaction nue : on l'enveloppe.

    {"recu_a": 1785000000.123, "origine": "direct", "tx": {...}}

`recu_a` est l'instant ou **notre** processus a recu le message. Sans cet
horodatage pose a l'entree, la latence de bout en bout demandee par le cahier
des charges serait tout simplement incalculable. `origine` distingue le flux
direct du rejeu d'historique, pour qu'une alerte de demonstration ne puisse
jamais etre confondue avec une alerte reelle.
"""

from __future__ import annotations

import json
import logging
import signal
import sys
import time

from confluent_kafka import Producer
from confluent_kafka.admin import AdminClient, NewTopic

from .. import config
from . import bitcoin_ws, heartbeat

log = logging.getLogger(__name__)

ORIGINE_DIRECT = "direct"
ORIGINE_REJEU = "rejeu"


def creer_sujet_si_absent(bootstrap: str | None = None) -> None:
    """Cree `tx.raw` avec la retention voulue, sans echouer s'il existe deja.

    On prefere creer le sujet explicitement plutot que de laisser Kafka le
    fabriquer a la volee : la creation automatique applique la retention par
    defaut de sept jours, soit environ 2,8 Go sur ce flux. Le disque de la
    machine ne le permet pas.
    """
    admin = AdminClient({"bootstrap.servers": bootstrap or config.KAFKA_BOOTSTRAP})
    sujet = NewTopic(
        config.KAFKA_TOPIC_TX,
        num_partitions=1,
        replication_factor=1,
        config={
            "retention.ms": str(config.KAFKA_RETENTION_HOURS * 3600 * 1000),
            # Message le plus gros observe : 169 804 octets. On laisse une marge
            # confortable sans autoriser n'importe quoi.
            "max.message.bytes": str(4 * 1024 * 1024),
        },
    )
    for nom, futur in admin.create_topics([sujet]).items():
        try:
            futur.result(timeout=30)
            log.info("sujet %s cree (retention %d h)", nom, config.KAFKA_RETENTION_HOURS)
        except Exception as exc:  # noqa: BLE001
            if "already exists" in str(exc).lower():
                log.info("sujet %s deja present", nom)
            else:
                raise


def _producteur(bootstrap: str | None = None) -> Producer:
    return Producer({
        "bootstrap.servers": bootstrap or config.KAFKA_BOOTSTRAP,
        # Le broker confirme l'ecriture avant qu'on considere le message envoye.
        # Sans cela, un redemarrage du broker perdrait silencieusement les
        # transactions en vol.
        "acks": "all",
        # Empeche qu'un reessai apres timeout ne cree un doublon.
        "enable.idempotence": True,
        # Petit regroupement : a 3 messages/s il change peu de chose, mais il
        # evite un aller-retour reseau par transaction.
        "linger.ms": 50,
        "compression.type": "none",
        "client.id": "sanctions-radar-producteur",
    })


def _accuse(erreur, message) -> None:
    """Rappel appele par Kafka pour chaque message, livre ou non."""
    if erreur is not None:
        # On journalise sans interrompre : le flux Bitcoin ne s'arrete pas pour
        # nous, et un message perdu vaut mieux qu'une chaine bloquee.
        log.error("echec de livraison Kafka : %s", erreur)


def produire(limite: int | None = None, bootstrap: str | None = None) -> dict:
    """Lit le flux Bitcoin et publie chaque transaction dans Kafka.

    Boucle indefiniment sauf si `limite` est fournie — ce que font les tests et
    le script de demonstration, qui doivent se terminer.
    """
    creer_sujet_si_absent(bootstrap)
    producteur = _producteur(bootstrap)
    stats = bitcoin_ws.FluxStats()
    publies = 0
    dernier_rapport = time.monotonic()

    for message in bitcoin_ws.flux_transactions(stats=stats,
                                                limite_messages=limite):
        corps = message.get("x") or {}
        txid = corps.get("hash")
        enveloppe = {
            "recu_a": time.time(),
            "origine": ORIGINE_DIRECT,
            # Le flux direct vient du mempool : par definition, rien n'est
            # encore inscrit dans un bloc.
            "statut_confirmation": "non_confirmee",
            "tx": corps,
        }
        producteur.produce(
            topic=config.KAFKA_TOPIC_TX,
            # La cle est l'identifiant de transaction : deux publications de la
            # meme transaction tombent dans la meme partition, ce qui garantit
            # leur ordre relatif.
            key=(txid or "").encode("utf-8"),
            value=json.dumps(enveloppe, separators=(",", ":")).encode("utf-8"),
            on_delivery=_accuse,
        )
        publies += 1
        # Traite les accuses de reception en attente sans bloquer.
        producteur.poll(0)
        heartbeat.battre("producteur")

        if time.monotonic() - dernier_rapport >= 30:
            log.info("%d transactions publiees | %.2f tx/s | %d reconnexion(s) "
                     "| message max %d o",
                     publies, stats.debit_tx_s, stats.reconnexions,
                     stats.message_max_octets)
            dernier_rapport = time.monotonic()

    # Vide la file d'envoi avant de rendre la main : sans ce `flush`, les
    # derniers messages seraient perdus a l'arret du processus.
    restants = producteur.flush(timeout=30)
    if restants:
        log.warning("%d message(s) non livre(s) a l'arret", restants)

    return {
        "publies": publies,
        "reconnexions": stats.reconnexions,
        "debit_tx_s": round(stats.debit_tx_s, 2),
        "octets": stats.octets,
        "message_max_octets": stats.message_max_octets,
    }


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    )

    # Arret propre sur signal : Docker envoie SIGTERM, on veut vider la file
    # d'envoi plutot que d'etre tue au milieu d'une publication.
    def _arret(signum, _frame):
        log.info("signal %s recu, arret du producteur", signum)
        sys.exit(0)

    signal.signal(signal.SIGTERM, _arret)
    signal.signal(signal.SIGINT, _arret)

    log.info("producteur demarre — flux %s vers %s/%s",
             config.BITCOIN_WS_URL, config.KAFKA_BOOTSTRAP, config.KAFKA_TOPIC_TX)
    resume = produire()
    log.info("producteur arrete : %s", resume)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
