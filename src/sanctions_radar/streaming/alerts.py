"""Persistance des alertes et des transactions retenues.

L'IDEMPOTENCE, ENCORE, ET POUR LA MEME RAISON
----------------------------------------------
Le consommateur Kafka valide ses offsets **apres** traitement. Si le processus
meurt entre l'ecriture d'une alerte et la validation de l'offset, la meme
transaction sera relue au redemarrage. C'est le comportement voulu — on prefere
traiter deux fois que perdre — mais il faut que la seconde ecriture ne cree pas
une seconde alerte.

La cle naturelle est donc `(txid, adresse, role)`, protegee par un index unique.
Kafka livre au moins une fois ; MongoDB rend le resultat observable exact.

POURQUOI ON NE STOCKE PAS TOUTES LES TRANSACTIONS
--------------------------------------------------
A 3 transactions/s et 1 654 octets par message, tout conserver represente
environ 640 Mo par jour. Le disque de la machine ne le permet pas, et la
phase 3 n'a besoin que des transactions rattachees au graphe de contamination.
On ne retient donc que celles qui touchent la liste surveillee.
"""

from __future__ import annotations

from datetime import datetime, timezone

from pymongo import ASCENDING, DESCENDING, UpdateOne

from .. import config
from .screening import Alerte, Transaction

# Statut de confirmation d'une transaction. Cette nuance n'est pas cosmetique :
#
#   * Le flux direct vient du **mempool**, la salle d'attente. Ces transactions
#     ne sont pas encore inscrites dans un bloc et certaines n'y seront jamais
#     (remplacement par frais superieurs, expiration). Alerter sur un paiement
#     qui n'a finalement pas eu lieu est un faux positif.
#   * Les transactions rejouees, elles, sont **deja dans la blockchain** : leur
#     existence est acquise.
#
# Melanger les deux sous une meme etiquette rendrait les alertes inexploitables
# par un analyste. Le statut suit donc la transaction, il n'est pas devine.
NON_CONFIRMEE = "non_confirmee"
CONFIRMEE = "confirmee"
STATUTS_CONNUS = frozenset({NON_CONFIRMEE, CONFIRMEE})


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def ensure_indexes(database) -> None:
    """Cree les index de la phase 2. Idempotent."""
    alertes = database[config.COLL_ALERTES]
    # Le garde-fou anti-doublon : une alerte est identifiee par la transaction,
    # l'adresse touchee et le role joue par cette adresse.
    alertes.create_index(
        [("txid", ASCENDING), ("adresse", ASCENDING), ("role", ASCENDING)],
        unique=True, name="uq_txid_adresse_role")
    # Pour afficher les alertes les plus recentes en tete.
    alertes.create_index([("detectee_a", DESCENDING)], name="ix_detectee_a")
    alertes.create_index([("adresse", ASCENDING)], name="ix_adresse")

    retenues = database[config.COLL_TX_RETENUES]
    retenues.create_index([("txid", ASCENDING)], unique=True, name="uq_txid")
    retenues.create_index([("observee_a", DESCENDING)], name="ix_observee_a")

    database[config.COLL_METRIQUES].create_index(
        [("mesuree_a", DESCENDING)], name="ix_mesuree_a")


def enregistrer_alerte(database, alerte: Alerte, transaction: Transaction,
                       origine: str, latence_s: float,
                       detenteurs: dict[str, str] | None = None,
                       statut_confirmation: str = NON_CONFIRMEE) -> int:
    """Ecrit une ligne par correspondance. Renvoie le nombre de nouvelles alertes.

    Une transaction qui touche trois adresses sanctionnees produit trois
    alertes : chacune est un fait distinct, avec son adresse, son role et son
    montant. Les agreger en une seule ligne obligerait un analyste a defaire
    l'agregation pour travailler.
    """
    detenteurs = detenteurs or {}
    maintenant = utc_now()
    operations = []

    for correspondance in alerte.correspondances:
        operations.append(UpdateOne(
            {"txid": alerte.txid,
             "adresse": correspondance.adresse,
             "role": correspondance.role},
            {
                "$setOnInsert": {
                    "txid": alerte.txid,
                    "adresse": correspondance.adresse,
                    "role": correspondance.role,
                    "detectee_a": maintenant,
                    "origine": origine,
                },
                "$set": {
                    "valeur_satoshi": correspondance.valeur_satoshi,
                    "valeur_exposee_satoshi": alerte.valeur_exposee_satoshi,
                    "total_sortie_satoshi": alerte.total_sortie_satoshi,
                    "sens": alerte.sens,
                    "detenteur": detenteurs.get(correspondance.adresse),
                    # Porte par le message, jamais devine : voir la note en
                    # tete de module.
                    "statut_confirmation": (
                        statut_confirmation if statut_confirmation in STATUTS_CONNUS
                        else NON_CONFIRMEE),
                    "latence_detection_s": round(latence_s, 4),
                },
            },
            upsert=True,
        ))

    if not operations:
        return 0
    resultat = database[config.COLL_ALERTES].bulk_write(operations, ordered=False)
    return resultat.upserted_count


def retenir_transaction(database, transaction: Transaction, origine: str) -> None:
    """Conserve la transaction qui a declenche une alerte.

    C'est la matiere premiere du graphe de la phase 3 : sans les entrees et les
    sorties, il n'y a aucune arete a parcourir pour propager la contamination.
    """
    database[config.COLL_TX_RETENUES].update_one(
        {"txid": transaction.txid},
        {
            "$setOnInsert": {"txid": transaction.txid, "observee_a": utc_now()},
            "$set": {
                "origine": origine,
                "horodatage_source": transaction.horodatage_source,
                "total_sortie_satoshi": transaction.total_sortie_satoshi,
                "entrees": [{"adresse": m.adresse, "valeur_satoshi": m.valeur_satoshi}
                            for m in transaction.entrees],
                "sorties": [{"adresse": m.adresse, "valeur_satoshi": m.valeur_satoshi}
                            for m in transaction.sorties],
            },
        },
        upsert=True,
    )


def enregistrer_metriques(database, mesures: dict) -> None:
    """Consigne un instantane des metriques du flux."""
    database[config.COLL_METRIQUES].insert_one({"mesuree_a": utc_now(), **mesures})


def charger_detenteurs(database, chaine: str) -> dict[str, str]:
    """Associe chaque adresse surveillee au nom de l'entite qui la detient.

    Une alerte qui dit « bc1qwtz… » n'apprend rien ; une alerte qui dit
    « LAZARUS GROUP » est directement exploitable.
    """
    curseur = database[config.COLL_SILVER_WALLETS].find(
        {"chain": chaine}, {"address": 1, "holders": 1, "_id": 0})
    detenteurs: dict[str, str] = {}
    for document in curseur:
        noms = document.get("holders") or []
        if noms:
            detenteurs[document["address"]] = noms[0]
    return detenteurs
