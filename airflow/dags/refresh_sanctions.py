"""DAG de rafraichissement quotidien des listes de sanctions.

CE QUE CE DAG GARANTIT
----------------------
* **Tous les jours**, a 03:00 UTC, sans intervention.
* **Sans doublon** : les ecritures sont idempotentes (index unique sur
  (chaine, adresse) + operateurs `$setOnInsert` / `$addToSet`). Rejouer la
  meme journee deux fois donne exactement le meme resultat.
* **Sans rattrapage inutile** : `catchup=False`. Rejouer 200 journees passees
  n'aurait aucun sens ici, puisque les sources ne publient que leur etat
  courant — on retelechargerait 200 fois la meme liste.
* **Une execution a la fois** : `max_active_runs=1`. Deux passes simultanees se
  disputeraient les memes cles Mongo pour rien.

POURQUOI DES REESSAIS AGRESSIFS
-------------------------------
Mesure du 29/07/2026 sur la machine cible : une coupure reseau sur 350 Mo
telecharges. Le module `http_stream` rattrape les coupures en cours de
telechargement ; les reessais d'Airflow couvrent le cas ou la source est
franchement indisponible.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta

from airflow.decorators import dag, task

log = logging.getLogger(__name__)

DEFAULT_ARGS = {
    "owner": "sanctions-radar",
    "retries": 3,
    "retry_delay": timedelta(minutes=5),
    "retry_exponential_backoff": True,
    "max_retry_delay": timedelta(minutes=30),
}


@dag(
    dag_id="refresh_sanctions_lists",
    description="Rafraichit les listes OFAC et OpenSanctions, alimente bronze puis silver",
    schedule="0 3 * * *",
    start_date=datetime(2026, 7, 1),
    catchup=False,
    max_active_runs=1,
    default_args=DEFAULT_ARGS,
    tags=["sanctions", "phase-1"],
    doc_md=__doc__,
)
def refresh_sanctions_lists():

    @task
    def preparer_base() -> str:
        """Cree les index, dont l'index unique qui interdit les doublons."""
        from sanctions_radar import config, store

        with store.connect() as client:
            store.ensure_indexes(client[config.MONGO_DB])
        return "index prets"

    @task
    def ingerer_ofac(**context) -> dict:
        """Liste SDN du Tresor americain (XML, ~29 Mo)."""
        from sanctions_radar import config, pipeline, store

        snapshot = context["ds"]          # date logique : rejouable a l'identique
        with store.connect() as client:
            _, rapport = pipeline.ingest_ofac(client[config.MONGO_DB], snapshot)
        return rapport.as_dict()

    @task
    def ingerer_opensanctions(**context) -> dict:
        """Collection `sanctions` d'OpenSanctions (JSON en flux, ~350 Mo)."""
        from sanctions_radar import config, pipeline, store

        snapshot = context["ds"]
        with store.connect() as client:
            _, rapport = pipeline.ingest_opensanctions(
                client[config.MONGO_DB], snapshot)
        return rapport.as_dict()

    @task
    def purger_bronze() -> int:
        """Supprime les instantanes bruts trop anciens.

        Sans cette purge, la couche bronze grossirait indefiniment sur une
        machine dont l'espace disque est la contrainte principale.
        """
        from sanctions_radar import config, store

        with store.connect() as client:
            supprimes = store.purge_bronze(client[config.MONGO_DB])
        log.info("bronze : %d documents purges", supprimes)
        return supprimes

    @task
    def consigner(rapport_ofac: dict, rapport_os: dict,
                  purges: int, **context) -> dict:
        """Journalise l'execution et publie les chiffres de controle.

        Sans ce journal, la question « pourquoi la liste n'a pas bouge hier ? »
        n'a pas de reponse.
        """
        from sanctions_radar import config, store

        snapshot = context["ds"]
        with store.connect() as client:
            database = client[config.MONGO_DB]
            resume = store.summarise(database)
            store.record_run(
                database, snapshot, [rapport_ofac, rapport_os],
                {"summary": resume, "bronze_purges": purges},
            )

        log.info("=== liste de criblage au %s ===", snapshot)
        log.info("  portefeuilles totaux : %d", resume["total_wallets"])
        log.info("  dont Bitcoin         : %d", resume["by_chain"].get("BTC", 0))
        log.info("  cites par 2 sources  : %d", resume["multi_source"])
        log.info("  incoherences         : %d", resume["with_disagreement"])
        log.info("  non verifiables      : %d", resume["unvalidated"])
        return resume

    base = preparer_base()
    ofac = ingerer_ofac()
    opensanctions = ingerer_opensanctions()
    purge = purger_bronze()

    # Les deux sources sont independantes : elles descendent en parallele.
    # La consignation depend des trois, par ses arguments.
    base >> [ofac, opensanctions] >> purge
    consigner(ofac, opensanctions, purge)


refresh_sanctions_lists()
