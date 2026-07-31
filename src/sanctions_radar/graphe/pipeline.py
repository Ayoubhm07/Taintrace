"""Enchainement de la phase 3 : choisir les graines, explorer, propager, charger.

Une seule implementation, appelee par le DAG Airflow **et** par le script de
demonstration. Ce qu'on montre au jury est donc exactement ce qui tourne.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone

from pymongo import ASCENDING, DESCENDING

from .. import config
from . import neo4j_store
from .cluster import etendre_semences
from .explorateur import CacheAdresses, explorer
from .taint import Propagation, propager

log = logging.getLogger(__name__)


def assurer_index(database) -> None:
    contaminations = database[config.COLL_CONTAMINATIONS]
    contaminations.create_index([("adresse", ASCENDING)], unique=True,
                                name="uq_adresse")
    contaminations.create_index([("valeur_contaminee_satoshi", DESCENDING)],
                                name="ix_valeur")
    contaminations.create_index([("saut", ASCENDING)], name="ix_saut")
    database[config.COLL_GRAPHE_RUNS].create_index([("construit_a", DESCENDING)],
                                                   name="ix_construit_a")
    CacheAdresses(database).assurer_index()


def choisir_semences(database, maximum: int | None = None) -> dict[str, str]:
    """Choisit les adresses sanctionnees d'ou partir, avec leur detenteur.

    On privilegie celles rattachees a une entite nommee : une chaine qui part
    de « LAZARUS GROUP » se defend mieux devant un jury qu'une suite de
    caracteres. On se limite en nombre parce que chaque graine coute un appel
    reseau et multiplie l'exploration en aval.
    """
    maximum = maximum if maximum is not None else config.GRAPHE_SEMENCES_MAX
    curseur = database[config.COLL_SILVER_WALLETS].find(
        {"chain": config.CHAINE_SURVEILLEE,
         "sources": "OFAC-SDN",
         "holders.0": {"$exists": True}},
        {"address": 1, "holders": 1, "_id": 0},
    ).limit(maximum)
    return {d["address"]: (d.get("holders") or ["inconnu"])[0] for d in curseur}


def enregistrer_contaminations(database, propagation: Propagation,
                               detenteurs: dict[str, str],
                               revelees: dict[str, str] | None = None) -> int:
    """Ecrit les contaminations en base, en remplacant les precedentes.

    Remplacement et non fusion : une contamination est le resultat d'un calcul
    sur un graphe donne. Melanger deux calculs faits sur deux graphes
    differents produirait un resultat qui ne correspond a rien.
    """
    collection = database[config.COLL_CONTAMINATIONS]
    collection.delete_many({})
    documents = []
    for contamination in propagation.contaminations.values():
        document = contamination.as_dict()
        document["detenteur"] = detenteurs.get(contamination.adresse)
        # Une adresse revelee par co-depense n'est pas sur la liste officielle,
        # mais son controle par l'entite sanctionnee est etabli. On distingue
        # les deux : un analyste ne doit pas confondre ce que l'autorite publie
        # et ce que notre heuristique deduit.
        revelee_par = (revelees or {}).get(contamination.adresse)
        document["revelee_par_codepense"] = revelee_par
        document["sanctionnee"] = contamination.saut == 0 and revelee_par is None
        document["meme_entite_que"] = revelee_par
        document["calculee_a"] = datetime.now(timezone.utc)
        documents.append(document)
    if documents:
        collection.insert_many(documents)
    return len(documents)


def construire(database, sauts: int | None = None,
               plafond_par_saut: int | None = None,
               seuil: float | None = None,
               semences_max: int | None = None,
               charger_neo4j: bool = True,
               activer_codepense: bool = True) -> dict:
    """Construit le graphe de contamination de bout en bout."""
    sauts = sauts if sauts is not None else config.GRAPHE_SAUTS
    plafond_par_saut = (plafond_par_saut if plafond_par_saut is not None
                        else config.GRAPHE_PLAFOND_PAR_SAUT)
    seuil = seuil if seuil is not None else config.GRAPHE_SEUIL

    assurer_index(database)
    detenteurs = choisir_semences(database, semences_max)
    if not detenteurs:
        raise RuntimeError(
            "aucune adresse sanctionnee disponible comme point de depart. "
            "Le DAG d'ingestion des listes a-t-il tourne ?")

    log.info("exploration depuis %d adresses sanctionnees, %d sauts, "
             "plafond %d, seuil %.4f",
             len(detenteurs), sauts, plafond_par_saut, seuil)

    cache = CacheAdresses(database, config.CACHE_HISTORIQUE_JOURS)
    cache.assurer_index()
    graphe, propagation, rapport = explorer(
        cache=cache, semences=set(detenteurs), sauts=sauts,
        plafond_par_saut=plafond_par_saut, seuil=seuil,
        pause_s=config.GRAPHE_PAUSE_S)

    # --- Regroupement par co-depense ---------------------------------------
    # La propagation ci-dessus ne suit que l'argent. Elle manque donc les
    # adresses qu'une entite sanctionnee POSSEDE mais vers lesquelles elle n'a
    # rien envoye directement. Mesure du 31/07/2026 : quatre adresses classees
    # a 0 % de contamination avaient co-signe une transaction avec une adresse
    # sanctionnee — des faux negatifs.
    resume_clusters: dict = {}
    revelees: dict[str, str] = {}
    if activer_codepense:
        etendues, clusters, revelees = etendre_semences(graphe, set(detenteurs))
        resume_clusters = clusters.resume()
        nouvelles = len(etendues) - len(detenteurs)
        if nouvelles:
            log.info("co-depense : %d adresse(s) revelee(s) comme appartenant "
                     "a une entite sanctionnee (%d CoinJoin ecarte(s))",
                     nouvelles, resume_clusters.get("coinjoins_ignores", 0))
            # Une adresse dont l'entite sanctionnee detient la cle est de fait
            # sous son controle : elle devient une graine a part entiere.
            for adresse, origine in revelees.items():
                detenteurs[adresse] = detenteurs.get(origine)
            propagation = propager(graphe, etendues, sauts=sauts, seuil=seuil)
            log.info("apres co-depense : %s", propagation.resume())

    enregistrees = enregistrer_contaminations(
        database, propagation, detenteurs, revelees)
    log.info("graphe : %s | propagation : %s",
             graphe.resume(), propagation.resume())

    resultat = {
        "semences": len(detenteurs),
        "graphe": graphe.resume(),
        "propagation": propagation.resume(),
        "exploration": rapport.as_dict(),
        "codepense": {**resume_clusters, "adresses_revelees": len(revelees)},
        "contaminations_enregistrees": enregistrees,
        "neo4j": None,
    }

    if charger_neo4j:
        with neo4j_store.pilote() as driver, driver.session() as session:
            # Reconstruction complete : le graphe est le resultat d'un calcul,
            # pas un historique a accumuler.
            neo4j_store.vider(session)
            resultat["neo4j"] = neo4j_store.charger(
                session, graphe, propagation, detenteurs, revelees)
        log.info("Neo4j : %s", resultat["neo4j"])

    database[config.COLL_GRAPHE_RUNS].insert_one({
        "construit_a": datetime.now(timezone.utc),
        "parametres": {"sauts": sauts, "plafond_par_saut": plafond_par_saut,
                       "seuil": seuil, "semences": len(detenteurs)},
        **resultat,
    })
    return resultat
