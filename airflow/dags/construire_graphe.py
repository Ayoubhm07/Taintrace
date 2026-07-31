"""DAG de construction du graphe de contamination.

POURQUOI UN DAG SEPARE DU RAFRAICHISSEMENT DES LISTES
------------------------------------------------------
Les deux traitements n'ont ni la meme duree, ni la meme frequence utile, ni le
meme mode d'echec :

| | `refresh_sanctions_lists` | `construire_graphe` |
|---|---|---|
| Duree | ~1 min | 5 a 20 min |
| Frequence utile | quotidienne (les listes bougent) | hebdomadaire (les adresses gelees ne bougent plus) |
| En cas d'echec | la liste de criblage vieillit | le graphe vieillit, le criblage continue |

Les fusionner ferait echouer le rafraichissement quotidien parce que
blockstream.info a eu un hoquet, ce qui serait absurde : le criblage temps
reel n'a pas besoin du graphe pour fonctionner.

DEPENDANCE
----------
Ce DAG a besoin de la liste de criblage : il part des adresses sanctionnees.
Il ne s'execute donc utilement qu'apres au moins une passe du DAG
d'ingestion — d'ou le message explicite quand aucune graine n'est disponible.
"""

from __future__ import annotations

import logging
import sys
from datetime import datetime, timedelta

from airflow import DAG
from airflow.operators.python import PythonOperator

if "/opt/airflow/src" not in sys.path:
    sys.path.insert(0, "/opt/airflow/src")

log = logging.getLogger(__name__)

ARGUMENTS = {
    "owner": "sanctions-radar",
    "retries": 2,
    # Attente longue entre deux essais : quand une API publique refuse, elle
    # refuse pour un moment. Reessayer dans la seconde ne sert a rien.
    "retry_delay": timedelta(minutes=15),
    "execution_timeout": timedelta(minutes=45),
}


def _base():
    from sanctions_radar import config, store
    client = store.connect()
    return client, client[config.MONGO_DB]


def construire_le_graphe(**contexte):
    """Explore, propage, charge dans Neo4j. Journalise des chiffres, pas des mots."""
    from sanctions_radar.graphe import pipeline

    client, database = _base()
    try:
        resultat = pipeline.construire(database)
    finally:
        client.close()

    exploration = resultat["exploration"]
    propagation = resultat["propagation"]
    log.info("graines : %d", resultat["semences"])
    log.info("exploration : %d adresses interrogees, %d appels reseau, "
             "%d lectures de cache, %.0f s",
             exploration["adresses_interrogees"], exploration["appels_reseau"],
             exploration["lectures_cache"], exploration["duree_s"])
    log.info("graphe : %s", resultat["graphe"])
    log.info("contamination : %d adresses touchees, repartition par saut %s",
             propagation["adresses_contaminees"], propagation["par_saut"])
    if exploration["adresses_ecartees_plafond"]:
        log.warning("%d adresses ecartees par le plafond : le parcours est "
                    "borne, pas exhaustif",
                    exploration["adresses_ecartees_plafond"])
    if exploration.get("interrompue"):
        log.warning("exploration interrompue : %s", exploration["interrompue"])
    return resultat


def consigner(**contexte):
    """Resume lisible de la derniere construction, pour les journaux Airflow."""
    from sanctions_radar import config

    client, database = _base()
    try:
        dernier = list(database[config.COLL_GRAPHE_RUNS]
                       .find({}, {"_id": 0}).sort("construit_a", -1).limit(1))
        contaminations = database[config.COLL_CONTAMINATIONS]
        au_dessus = contaminations.count_documents(
            {"sanctionnee": False, "part": {"$gte": 0.10}})
        log.info("contaminations enregistrees : %d, dont %d au-dessus de 10 %%",
                 contaminations.count_documents({}), au_dessus)
        if dernier:
            log.info("derniere construction : %s", dernier[0].get("construit_a"))
        return {"contaminations": contaminations.count_documents({}),
                "au_dessus_de_10_pourcent": au_dessus}
    finally:
        client.close()


with DAG(
    dag_id="construire_graphe",
    description="Explore le graphe des transactions et propage la contamination",
    default_args=ARGUMENTS,
    # Hebdomadaire : les adresses sanctionnees sont gelees, leur historique ne
    # change quasiment plus. Une reconstruction quotidienne consommerait vingt
    # minutes de reseau par jour pour un resultat identique.
    schedule="0 4 * * 1",
    start_date=datetime(2026, 7, 1),
    catchup=False,
    max_active_runs=1,
    tags=["phase-3", "graphe", "contamination"],
) as dag:

    tache_construire = PythonOperator(
        task_id="construire",
        python_callable=construire_le_graphe,
    )

    tache_consigner = PythonOperator(
        task_id="consigner",
        python_callable=consigner,
    )

    tache_construire >> tache_consigner
