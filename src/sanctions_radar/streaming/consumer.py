"""Consommateur : lit `tx.raw`, crible, ecrit les alertes.

LES GARANTIES, ENONCEES SANS TRICHER
-------------------------------------
Kafka livre **au moins une fois** (`at-least-once`). On valide l'offset *apres*
avoir traite le message : si le processus meurt entre les deux, la transaction
sera relue. C'est un choix, pas un defaut — l'inverse (valider avant traiter)
ferait perdre des transactions, ce qui est inacceptable pour un systeme de
criblage.

L'`exactly-once` n'existe pas de bout en bout ici, et pretendre le contraire
serait faux. On obtient le meme resultat observable autrement : l'ecriture des
alertes est **idempotente**, protegee par un index unique sur
`(txid, adresse, role)`. Rejouer un message ne cree pas de seconde alerte.

LE RECHARGEMENT DE LA LISTE SURVEILLEE
---------------------------------------
La liste vit en memoire — c'est ce qui donne le criblage a temps constant.
Mais Airflow la met a jour chaque nuit. Un consommateur qui ne la relirait
jamais criblerait indefiniment une liste perimee. On la recharge donc toutes
les `WATCHLIST_REFRESH_S` secondes (300 par defaut), et on journalise chaque
changement : c'est ainsi qu'on voit une nouvelle designation entrer en vigueur.
"""

from __future__ import annotations

import json
import logging
import signal
import sys
import time

from confluent_kafka import Consumer, KafkaError, KafkaException

from .. import config, store
from . import alerts, heartbeat, metrics
from .screening import cribler, parse_transaction

log = logging.getLogger(__name__)

# Cadence des rapports de metriques, en secondes.
PERIODE_RAPPORT_S = 30


class ListeSurveillee:
    """Garde la liste d'adresses en memoire et la rafraichit periodiquement."""

    def __init__(self, database, chaine: str, periode_s: int):
        self.database = database
        self.chaine = chaine
        self.periode_s = periode_s
        self.adresses: frozenset[str] = frozenset()
        self.detenteurs: dict[str, str] = {}
        # Adresses reellement publiees par une autorite. Seules celles-ci
        # declenchent une gravite CRITIQUE : elles engagent une obligation
        # legale, contrairement a celles deduites par co-depense.
        self.officielles: frozenset[str] = frozenset()
        self._dernier_chargement = 0.0
        self.recharger(force=True)

    def recharger(self, force: bool = False) -> bool:
        """Relit la liste si le delai est ecoule. Renvoie True si elle a change."""
        if not force and time.monotonic() - self._dernier_chargement < self.periode_s:
            return False
        self._dernier_chargement = time.monotonic()

        nouvelles = store.load_screening_set(self.database, self.chaine)
        if nouvelles == self.adresses:
            return False

        entrantes = len(nouvelles - self.adresses)
        sortantes = len(self.adresses - nouvelles)
        self.adresses = nouvelles
        self.detenteurs = alerts.charger_detenteurs(self.database, self.chaine)
        self.officielles = alerts.charger_officielles(self.database, self.chaine)
        log.info("liste surveillee : %d adresses %s (+%d, -%d), "
                 "dont %d sur liste officielle",
                 len(self.adresses), self.chaine, entrantes, sortantes,
                 len(self.officielles))
        return True


def _consommateur(bootstrap: str | None, groupe: str | None) -> Consumer:
    return Consumer({
        "bootstrap.servers": bootstrap or config.KAFKA_BOOTSTRAP,
        "group.id": groupe or config.KAFKA_GROUP_CRIBLAGE,
        # Au premier demarrage, on lit tout ce que le sujet a conserve. C'est ce
        # qui permet de rejouer une demonstration sur des donnees deja publiees.
        "auto.offset.reset": "earliest",
        # Validation manuelle : voir la note en tete de module.
        "enable.auto.commit": False,
        "max.poll.interval.ms": 300000,
    })


def consommer(database, limite: int | None = None,
              bootstrap: str | None = None, groupe: str | None = None,
              duree_max_s: float | None = None) -> dict:
    """Boucle de criblage. Renvoie les metriques finales.

    `limite` et `duree_max_s` n'existent que pour les tests et la demonstration,
    qui doivent se terminer. En exploitation, la boucle est sans fin.
    """
    alerts.ensure_indexes(database)
    surveillees = ListeSurveillee(database, config.CHAINE_SURVEILLEE,
                                  config.WATCHLIST_REFRESH_S)
    compteurs = metrics.Compteurs()
    consommateur = _consommateur(bootstrap, groupe)
    consommateur.subscribe([config.KAFKA_TOPIC_TX])
    log.info("abonne au sujet %s, groupe %s",
             config.KAFKA_TOPIC_TX, groupe or config.KAFKA_GROUP_CRIBLAGE)

    dernier_rapport = time.monotonic()
    debut = time.monotonic()

    try:
        while True:
            if limite and compteurs.traitees >= limite:
                break
            if duree_max_s and time.monotonic() - debut >= duree_max_s:
                break

            message = consommateur.poll(timeout=1.0)
            # Signale que la boucle avance, y compris quand aucun message
            # n'arrive : c'est precisement le cas ou l'on veut distinguer
            # « rien a faire » de « bloque ».
            heartbeat.battre("criblage")

            if message is None:
                # Aucun message : on en profite pour rafraichir la liste et
                # publier les metriques. Rester inactif ne veut pas dire rester
                # muet.
                surveillees.recharger()
                dernier_rapport = _rapporter_si_temps(
                    database, compteurs, dernier_rapport)
                continue

            if message.error():
                if message.error().code() == KafkaError._PARTITION_EOF:
                    continue
                raise KafkaException(message.error())

            _traiter(database, message, surveillees, compteurs)

            # Validation apres traitement : garantie « au moins une fois ».
            consommateur.commit(message=message, asynchronous=False)

            surveillees.recharger()
            dernier_rapport = _rapporter_si_temps(
                database, compteurs, dernier_rapport)

    finally:
        consommateur.close()

    finales = compteurs.instantane()
    alerts.enregistrer_metriques(database, {**finales, "type": "final"})
    return finales


def _traiter(database, message, surveillees: ListeSurveillee,
             compteurs: metrics.Compteurs) -> None:
    """Crible un message et ecrit l'alerte s'il y a lieu."""
    try:
        enveloppe = json.loads(message.value())
    except (ValueError, TypeError):
        compteurs.messages_illisibles += 1
        log.warning("message Kafka illisible ignore (offset %s)", message.offset())
        return

    recu_a = enveloppe.get("recu_a") or time.time()
    origine = enveloppe.get("origine", "inconnue")

    transaction = parse_transaction(enveloppe.get("tx") or {})
    if transaction is None:
        compteurs.messages_illisibles += 1
        return

    alerte = cribler(transaction, surveillees.adresses)
    # La latence est mesuree jusqu'ici : criblage termine, verdict rendu.
    latence_s = max(0.0, time.time() - float(recu_a))
    compteurs.enregistrer(latence_s, alerte is not None)

    if alerte is None:
        return

    compte_rendu = alerts.traiter(
        database, alerte, transaction, origine, latence_s,
        surveillees.detenteurs, surveillees.officielles,
        statut_confirmation=enveloppe.get("statut_confirmation",
                                          alerts.NON_CONFIRMEE))
    alerts.retenir_transaction(database, transaction, origine)

    if compte_rendu["nouvelle"]:
        # UNE ligne par transaction, et non une par adresse touchee : c'est la
        # correction de la fatigue d'alerte. Le detail des correspondances est
        # dans le document, pas dans le journal.
        log.warning(
            "ALERTE [%s] | %s | %d adresse(s) touchee(s) | dossier %s%s | tx %s",
            compte_rendu["gravite"].upper(), alerte.sens,
            compte_rendu["correspondances"], compte_rendu["dossier"],
            " (NOUVEAU)" if compte_rendu.get("dossier_nouveau") else "",
            alerte.txid)


def _rapporter_si_temps(database, compteurs: metrics.Compteurs,
                        dernier: float) -> float:
    """Journalise et stocke les metriques toutes les PERIODE_RAPPORT_S."""
    if time.monotonic() - dernier < PERIODE_RAPPORT_S:
        return dernier
    # Une seule photographie, reutilisee : `instantane()` deplace le repere du
    # debit instantane, l'appeler deux fois afficherait 0 tx/s en permanence.
    instantane = compteurs.instantane()
    log.info("metriques | %s", compteurs.resume_lisible(instantane))
    alerts.enregistrer_metriques(database, {**instantane, "type": "periodique"})
    return time.monotonic()


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s",
    )

    def _arret(signum, _frame):
        log.info("signal %s recu, arret du consommateur", signum)
        sys.exit(0)

    signal.signal(signal.SIGTERM, _arret)
    signal.signal(signal.SIGINT, _arret)

    client = store.connect()
    database = client[config.MONGO_DB]
    log.info("consommateur demarre — criblage de la chaine %s",
             config.CHAINE_SURVEILLEE)
    try:
        resume = consommer(database)
    finally:
        client.close()
    log.info("consommateur arrete : %s", resume)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
