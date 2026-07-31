"""Alertes, dossiers et cycle de vie.

LE DEFAUT QUE CE MODULE CORRIGE
--------------------------------
Premiere version : une ligne d'alerte par **adresse touchee**. Mesure du
31/07/2026 : **49 alertes pour 16 transactions reelles**, dont une seule
transaction en generant **onze**.

Un analyste ouvrait l'outil et voyait onze alertes pour un seul virement. C'est
de la fatigue d'alerte fabriquee par construction — le mode d'echec le plus
courant des dispositifs de conformite. Ce ne sont pas les alertes manquees qui
tuent un dispositif, ce sont les alertes trop nombreuses.

LE MODELE A DEUX NIVEAUX
-------------------------
On separe ce qui s'est passe de ce sur quoi un humain travaille :

| | Unite | Cle | Repond a |
|---|---|---|---|
| **Alerte** | une transaction | `txid` | « que s'est-il passe ? » |
| **Dossier** | une entite | nom du detenteur | « sur quoi dois-je travailler ? » |

Une transaction qui touche trois adresses de *Xiaobing YAN* produit **une**
alerte contenant trois correspondances, rattachee au **dossier Xiaobing YAN**
qui accumule tout ce qui concerne cette entite.

C'est le modele des outils professionnels, et il tient en une phrase : les
alertes sont des faits, les dossiers sont du travail.

L'IDEMPOTENCE, TOUJOURS
------------------------
Kafka livre au moins une fois. Rejouer une transaction ne doit creer ni une
seconde alerte ni un second dossier : index unique sur `txid` d'un cote, sur
`dossier_id` de l'autre, et operateurs d'ecriture idempotents.
"""

from __future__ import annotations

import logging
import re
import unicodedata
from datetime import datetime, timezone

from pymongo import ASCENDING, DESCENDING

from .. import config
from . import gravite as niveaux
from . import notifications
from .screening import Alerte, Transaction

log = logging.getLogger(__name__)

# --- Statut de confirmation de la transaction ------------------------------
# Le flux direct vient du mempool : ces transactions ne sont pas encore dans un
# bloc et certaines n'y seront jamais (remplacement, expiration). Les
# transactions rejouees, elles, sont deja inscrites. Melanger les deux sous une
# meme etiquette rendrait les alertes inexploitables.
NON_CONFIRMEE = "non_confirmee"
CONFIRMEE = "confirmee"
STATUTS_CONNUS = frozenset({NON_CONFIRMEE, CONFIRMEE})

# --- Cycle de vie d'un dossier ---------------------------------------------
NOUVELLE = "nouvelle"
EN_COURS = "en_cours"
CLASSEE = "classee"
CYCLE_DE_VIE = (NOUVELLE, EN_COURS, CLASSEE)


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def identifiant_dossier(detenteur: str | None, adresse: str) -> str:
    """Cle de regroupement : l'entite si on la connait, l'adresse sinon.

    Un analyste travaille sur « Xiaobing YAN », pas sur trente adresses
    separees. Quand le detenteur est inconnu, l'adresse fait office d'entite —
    c'est la meilleure approximation disponible.
    """
    if detenteur:
        sans_accent = unicodedata.normalize("NFKD", detenteur)
        sans_accent = sans_accent.encode("ascii", "ignore").decode("ascii")
        slug = re.sub(r"[^a-z0-9]+", "-", sans_accent.lower()).strip("-")
        if slug:
            return f"entite:{slug}"
    return f"adresse:{adresse}"


def ensure_indexes(database) -> None:
    """Cree les index. Idempotent."""
    alertes = database[config.COLL_ALERTES]
    # UNE alerte par transaction : c'est la correction du defaut de fatigue.
    alertes.create_index([("txid", ASCENDING)], unique=True, name="uq_txid")
    alertes.create_index([("detectee_a", DESCENDING)], name="ix_detectee_a")
    alertes.create_index([("dossier_id", ASCENDING)], name="ix_dossier")
    alertes.create_index([("gravite", ASCENDING)], name="ix_gravite")
    alertes.create_index([("adresses", ASCENDING)], name="ix_adresses")

    dossiers = database[config.COLL_DOSSIERS]
    dossiers.create_index([("dossier_id", ASCENDING)], unique=True,
                          name="uq_dossier")
    dossiers.create_index([("statut", ASCENDING), ("rang_gravite", ASCENDING)],
                          name="ix_file_de_travail")
    dossiers.create_index([("derniere_alerte_a", DESCENDING)], name="ix_recence")

    retenues = database[config.COLL_TX_RETENUES]
    retenues.create_index([("txid", ASCENDING)], unique=True, name="uq_txid")
    retenues.create_index([("observee_a", DESCENDING)], name="ix_observee_a")

    database[config.COLL_METRIQUES].create_index(
        [("mesuree_a", DESCENDING)], name="ix_mesuree_a")


# --------------------------------------------------------------------------
# Alertes — un fait, une transaction
# --------------------------------------------------------------------------

def construire_alerte(alerte: Alerte, origine: str, latence_s: float,
                      detenteurs: dict[str, str],
                      officielles: frozenset[str],
                      statut_confirmation: str = NON_CONFIRMEE) -> dict:
    """Assemble le document d'alerte. Fonction pure, donc testable seule."""
    correspondances = [{
        "adresse": c.adresse,
        "role": c.role,
        "valeur_satoshi": c.valeur_satoshi,
        "detenteur": detenteurs.get(c.adresse),
        "sur_liste_officielle": c.adresse in officielles,
    } for c in alerte.correspondances]

    adresses = [c["adresse"] for c in correspondances]
    touche_officielle = any(c["sur_liste_officielle"] for c in correspondances)
    # L'entite retenue pour le dossier : la premiere nommee, sinon la premiere
    # adresse. Une transaction touchant deux entites distinctes est rare ; le
    # cas est trace par `entites`.
    nommes = [c["detenteur"] for c in correspondances if c["detenteur"]]

    return {
        "txid": alerte.txid,
        "detectee_a": utc_now(),
        "origine": origine,
        "statut_confirmation": (statut_confirmation
                                if statut_confirmation in STATUTS_CONNUS
                                else NON_CONFIRMEE),
        "sens": alerte.sens,
        "correspondances": correspondances,
        "adresses": adresses,
        "entites": sorted(set(nommes)),
        "nb_correspondances": len(correspondances),
        "valeur_exposee_satoshi": alerte.valeur_exposee_satoshi,
        "total_sortie_satoshi": alerte.total_sortie_satoshi,
        "touche_liste_officielle": touche_officielle,
        "gravite": niveaux.evaluer(alerte.valeur_exposee_satoshi, touche_officielle),
        "latence_detection_s": round(latence_s, 4),
        "dossier_id": identifiant_dossier(nommes[0] if nommes else None,
                                          adresses[0]),
    }


def enregistrer_alerte(database, document: dict) -> bool:
    """Ecrit l'alerte. Renvoie True seulement si elle est nouvelle.

    Le booleen compte : c'est lui qui evite de notifier deux fois la meme
    transaction quand Kafka la relivre.
    """
    resultat = database[config.COLL_ALERTES].update_one(
        {"txid": document["txid"]},
        {"$setOnInsert": document},
        upsert=True,
    )
    return resultat.upserted_id is not None


# --------------------------------------------------------------------------
# Dossiers — ce sur quoi un humain travaille
# --------------------------------------------------------------------------

def rattacher_au_dossier(database, document: dict) -> tuple[dict, bool]:
    """Ajoute l'alerte a son dossier. Renvoie (dossier, dossier_nouveau).

    Le dossier accumule : nombre d'alertes, valeur totale exposee, adresses
    concernees. Sa gravite est celle de son alerte **la plus grave**, jamais
    une moyenne — une affaire contenant un fait critique reste critique, meme
    noyee dans vingt faits mineurs.
    """
    collection = database[config.COLL_DOSSIERS]
    dossier_id = document["dossier_id"]
    maintenant = document["detectee_a"]
    entite = document["entites"][0] if document["entites"] else document["adresses"][0]

    existant = collection.find_one({"dossier_id": dossier_id})
    gravite = document["gravite"]
    if existant:
        gravite = niveaux.plus_grave(gravite, existant.get("gravite", niveaux.BASSE))

    collection.update_one(
        {"dossier_id": dossier_id},
        {
            "$setOnInsert": {
                "dossier_id": dossier_id,
                "entite": entite,
                "ouvert_a": maintenant,
                # Un dossier nait « nouvelle » : personne ne l'a encore regarde.
                "statut": NOUVELLE,
                "assigne_a": None,
                "commentaires": [],
            },
            "$set": {
                "derniere_alerte_a": maintenant,
                "gravite": gravite,
                # Champ redondant avec `gravite`, mais indexable pour trier la
                # file de travail par urgence sans logique applicative.
                "rang_gravite": niveaux.rang(gravite),
                "touche_liste_officielle": (
                    document["touche_liste_officielle"]
                    or bool(existant and existant.get("touche_liste_officielle"))),
            },
            "$inc": {
                "nb_alertes": 1,
                "valeur_exposee_satoshi": document["valeur_exposee_satoshi"],
            },
            "$addToSet": {"adresses": {"$each": document["adresses"]}},
        },
        upsert=True,
    )
    dossier = collection.find_one({"dossier_id": dossier_id}, {"_id": 0})
    dossier["derniere_transaction"] = document["txid"]
    return dossier, existant is None


def changer_statut(database, dossier_id: str, statut: str,
                   par: str = "analyste", commentaire: str = "") -> bool:
    """Fait avancer un dossier dans son cycle de vie.

    Sans cette trace, impossible de repondre a « qu'avez-vous fait de cette
    alerte ? » — la seule question qu'un regulateur pose vraiment.
    """
    if statut not in CYCLE_DE_VIE:
        raise ValueError(f"statut inconnu : {statut}. Attendu : {CYCLE_DE_VIE}")

    maj: dict = {"$set": {"statut": statut, "modifie_a": utc_now()},
                 "$push": {"commentaires": {
                     "a": utc_now(), "par": par, "statut": statut,
                     "texte": commentaire}}}
    if statut == EN_COURS:
        maj["$set"]["assigne_a"] = par
    if statut == CLASSEE:
        maj["$set"]["classee_a"] = utc_now()

    resultat = database[config.COLL_DOSSIERS].update_one(
        {"dossier_id": dossier_id}, maj)
    return resultat.matched_count > 0


def file_de_travail(database, limite: int = 20,
                    inclure_classes: bool = False) -> list[dict]:
    """Dossiers a traiter, du plus urgent au moins urgent.

    Tri par gravite puis par recence : c'est l'ordre dans lequel un analyste
    doit ouvrir sa journee.

    `inclure_classes` ramene les dossiers clos. Sans cette option, un dossier
    classe disparaissait definitivement de l'interface, sans aucun moyen de le
    consulter ni de le rouvrir — defaut signale le 31/07/2026. Un outil de
    conformite doit pouvoir rendre compte de ce qu'il a ferme, et pourquoi.
    """
    filtre: dict = {} if inclure_classes else {"statut": {"$ne": CLASSEE}}
    return list(database[config.COLL_DOSSIERS]
                .find(filtre, {"_id": 0})
                .sort([("rang_gravite", ASCENDING),
                       ("derniere_alerte_a", DESCENDING)])
                .limit(limite))


# --------------------------------------------------------------------------
# Orchestration
# --------------------------------------------------------------------------

def traiter(database, alerte: Alerte, transaction: Transaction, origine: str,
            latence_s: float, detenteurs: dict[str, str],
            officielles: frozenset[str],
            statut_confirmation: str = NON_CONFIRMEE) -> dict:
    """Chaine complete : alerte -> dossier -> notification.

    Renvoie un compte rendu de ce qui a reellement ete fait, pour que le
    consommateur puisse le journaliser sans deviner.
    """
    document = construire_alerte(alerte, origine, latence_s, detenteurs,
                                 officielles, statut_confirmation)
    nouvelle = enregistrer_alerte(database, document)

    if not nouvelle:
        # Transaction deja traitee : Kafka l'a relivree. On ne recompte pas et
        # on ne renotifie pas.
        return {"nouvelle": False, "dossier": document["dossier_id"],
                "gravite": document["gravite"], "notification": None}

    dossier, dossier_nouveau = rattacher_au_dossier(database, document)
    resultat = notifications.notifier(dossier)

    return {
        "nouvelle": True,
        "dossier": document["dossier_id"],
        "dossier_nouveau": dossier_nouveau,
        "gravite": document["gravite"],
        "correspondances": document["nb_correspondances"],
        "notification": resultat.as_dict(),
    }


# --------------------------------------------------------------------------
# Transactions retenues et metriques
# --------------------------------------------------------------------------

def retenir_transaction(database, transaction: Transaction, origine: str) -> None:
    """Conserve la transaction qui a declenche une alerte.

    Matiere premiere du graphe : sans les entrees et les sorties, il n'y a
    aucune arete a parcourir pour propager la contamination.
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


def charger_officielles(database, chaine: str) -> frozenset[str]:
    """Adresses reellement publiees par une autorite.

    Distinction cardinale : ces adresses engagent une obligation legale. Celles
    deduites par co-depense representent le meme risque, mais ce n'est pas la
    meme affirmation — et la gravite CRITIQUE est reservee aux premieres.
    """
    return frozenset(
        d["address"] for d in database[config.COLL_SILVER_WALLETS].find(
            {"chain": chaine}, {"address": 1, "_id": 0}))
