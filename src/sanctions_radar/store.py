"""Persistance MongoDB : couche bronze, couche silver, journal d'execution.

LE DECOUPAGE BRONZE / SILVER, ET A QUOI IL SERT VRAIMENT
--------------------------------------------------------
* **Bronze** : la donnee telle que la source l'a publiee, datee du jour de
  collecte. Aucune interpretation. Si demain on decouvre que le parseur d'OFAC
  rate un format d'adresse, on corrige le parseur et on **rejoue le silver
  depuis le bronze** — sans re-telecharger 350 Mo et sans avoir perdu ce que la
  source disait ce jour-la (les listes de sanctions changent, l'historique ne
  se rattrape pas).
* **Silver** : la liste de criblage. Une ligne par couple (chaine, adresse),
  peu importe combien de sources la citent.

L'IDEMPOTENCE, QUI EST UNE EXIGENCE ET PAS UN CONFORT
-----------------------------------------------------
Le rafraichissement tourne tous les jours sur des listes qui bougent peu. Sans
precaution, la meme adresse Bitcoin serait inseree 30 fois en un mois.
Deux garde-fous, complementaires :
  1. un index **unique** sur (chain, address) — la base refuse le doublon ;
  2. des operateurs d'ecriture **idempotents** (`$setOnInsert`, `$addToSet`) —
     rejouer la meme journee deux fois donne exactement le meme resultat.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from pymongo import ASCENDING, MongoClient, UpdateOne
from pymongo.errors import BulkWriteError

from . import config
from .model import IngestionReport, SanctionedWallet


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def connect() -> MongoClient:
    """Ouvre la connexion Mongo et echoue vite si le serveur ne repond pas."""
    settings = config.mongo_settings()
    # `serverSelectionTimeoutMS` court : on prefere un DAG en echec en 5 s a une
    # tache qui reste bloquee 30 minutes sans rien dire.
    client = MongoClient(settings.uri, serverSelectionTimeoutMS=5000)
    client.admin.command("ping")
    return client


def ensure_indexes(database) -> None:
    """Cree les index. Idempotent : MongoDB ignore un index deja present."""
    silver = database[config.COLL_SILVER_WALLETS]
    # LE garde-fou anti-doublon exige par le cahier des charges.
    silver.create_index([("chain", ASCENDING), ("address", ASCENDING)],
                        unique=True, name="uq_chain_address")
    # Sert au criblage : on charge en memoire toutes les adresses d'une chaine.
    silver.create_index([("chain", ASCENDING)], name="ix_chain")
    # Sert a reperer les radiations : une adresse plus revue depuis N jours.
    silver.create_index([("last_seen", ASCENDING)], name="ix_last_seen")

    for name in (config.COLL_BRONZE_OFAC, config.COLL_BRONZE_OPENSANCTIONS):
        bronze = database[name]
        bronze.create_index(
            [("snapshot_date", ASCENDING), ("source_id", ASCENDING)],
            unique=True, name="uq_snapshot_source",
        )

    database[config.COLL_INGESTION_RUNS].create_index(
        [("started_at", ASCENDING)], name="ix_started_at")


# --------------------------------------------------------------------------
# Couche bronze
# --------------------------------------------------------------------------

def write_bronze(database, collection_name: str, records, snapshot_date: str) -> int:
    """Ecrit les enregistrements bruts du jour. Rejouer la meme date ne cree rien.

    `records` est un iterable de couples (identifiant_source, document_brut).
    Le document est ecrit tel quel : c'est tout l'interet du bronze.
    """
    operations = []
    for source_id, document in records:
        operations.append(UpdateOne(
            {"snapshot_date": snapshot_date, "source_id": str(source_id)},
            {
                "$setOnInsert": {
                    "snapshot_date": snapshot_date,
                    "source_id": str(source_id),
                    "collected_at": utc_now(),
                },
                "$set": {"payload": document},
            },
            upsert=True,
        ))

    if not operations:
        return 0
    # Ecriture par lots de 1 000 : un `bulk_write` de 300 000 operations ferait
    # exploser la memoire du conteneur Airflow pour aucun gain de debit.
    written = 0
    for start in range(0, len(operations), 1000):
        result = database[collection_name].bulk_write(
            operations[start:start + 1000], ordered=False)
        written += result.upserted_count + result.modified_count
    return written


def purge_bronze(database, older_than_days: int | None = None) -> int:
    """Supprime les instantanes bronze trop anciens.

    Sans cette purge, le bronze grossit d'environ 2 800 documents par jour. Sur
    une machine a 13 Go libres, laisser filer serait une faute d'exploitation.
    """
    days = older_than_days if older_than_days is not None else config.BRONZE_RETENTION_DAYS
    cutoff = (utc_now() - timedelta(days=days)).strftime("%Y-%m-%d")
    deleted = 0
    for name in (config.COLL_BRONZE_OFAC, config.COLL_BRONZE_OPENSANCTIONS):
        deleted += database[name].delete_many(
            {"snapshot_date": {"$lt": cutoff}}).deleted_count
    return deleted


# --------------------------------------------------------------------------
# Couche silver
# --------------------------------------------------------------------------

def upsert_wallets(database, wallets: list[SanctionedWallet]) -> dict:
    """Fusionne les portefeuilles dans la liste de criblage, sans doublon.

    Ce que fait chaque operateur, et pourquoi :
      * `$setOnInsert first_seen` : la date de premiere apparition ne doit
        jamais etre ecrasee par un rafraichissement ulterieur.
      * `$set last_seen` : mise a jour a chaque passage. Une adresse dont le
        `last_seen` decroche est une adresse **radiee** par l'autorite — c'est
        ainsi qu'on detecte les levees de sanction, sans machinerie en plus.
      * `$addToSet` : ajoute sans dupliquer. Deux sources qui citent la meme
        adresse produisent une ligne avec deux sources, pas deux lignes.
    """
    if not wallets:
        return {"matched": 0, "upserted": 0, "modified": 0}

    now = utc_now()
    operations = []
    for wallet in wallets:
        add_to_set: dict = {"sources": wallet.source,
                            "source_ids": f"{wallet.source}:{wallet.source_id}"}
        if wallet.holder:
            add_to_set["holders"] = wallet.holder
        if wallet.programs:
            add_to_set["programs"] = {"$each": list(wallet.programs)}
        if wallet.datasets:
            add_to_set["datasets"] = {"$each": list(wallet.datasets)}

        operations.append(UpdateOne(
            {"chain": wallet.chain, "address": wallet.address},
            {
                "$setOnInsert": {"chain": wallet.chain,
                                 "address": wallet.address,
                                 "first_seen": now},
                "$set": {"last_seen": now,
                         "currency_disagreement": wallet.currency_disagreement,
                         "address_validated": wallet.address_validated},
                "$addToSet": add_to_set,
            },
            upsert=True,
        ))

    matched = upserted = modified = 0
    for start in range(0, len(operations), 1000):
        batch = operations[start:start + 1000]
        try:
            result = database[config.COLL_SILVER_WALLETS].bulk_write(
                batch, ordered=False)
        except BulkWriteError as exc:
            # Une collision sur l'index unique signifie que deux operations du
            # meme lot visaient la meme cle : c'est un bug de deduplication en
            # amont, pas un incident a avaler en silence.
            duplicates = [e for e in exc.details.get("writeErrors", [])
                          if e.get("code") == 11000]
            if len(duplicates) != len(exc.details.get("writeErrors", [])):
                raise
            result = exc.details
            matched += result.get("nMatched", 0)
            upserted += len(result.get("upserted", []))
            modified += result.get("nModified", 0)
            continue
        matched += result.matched_count
        upserted += result.upserted_count
        modified += result.modified_count

    return {"matched": matched, "upserted": upserted, "modified": modified}


def load_screening_set(database, chain: str = "BTC") -> frozenset[str]:
    """Charge en memoire toutes les adresses sanctionnees d'une chaine.

    C'est le coeur du criblage : un ensemble Python donne un test
    d'appartenance en temps constant. Mesure du 29/07/2026 : environ 600
    adresses Bitcoin, soit quelques dizaines de kilo-octets. Aucune raison
    d'aller chercher une base de donnees a chaque transaction.
    """
    cursor = database[config.COLL_SILVER_WALLETS].find(
        {"chain": chain}, {"address": 1, "_id": 0})
    return frozenset(document["address"] for document in cursor)


# --------------------------------------------------------------------------
# Journal d'execution
# --------------------------------------------------------------------------

def record_run(database, snapshot_date: str,
               reports: list[IngestionReport | dict], outcome: dict) -> None:
    """Consigne ce qu'une execution a fait. Repond a "pourquoi rien n'a bouge ?".

    Accepte des rapports sous forme d'objet ou de dictionnaire : Airflow fait
    transiter les valeurs entre taches en JSON, elles reviennent en dictionnaire.
    """
    database[config.COLL_INGESTION_RUNS].insert_one({
        "snapshot_date": snapshot_date,
        "started_at": utc_now(),
        "reports": [r if isinstance(r, dict) else r.as_dict() for r in reports],
        "outcome": outcome,
    })


def summarise(database) -> dict:
    """Chiffres de controle, affiches en fin de DAG et par le script de demo."""
    silver = database[config.COLL_SILVER_WALLETS]
    by_chain = list(silver.aggregate([
        {"$group": {"_id": "$chain", "n": {"$sum": 1}}},
        {"$sort": {"n": -1}},
    ]))
    return {
        "total_wallets": silver.count_documents({}),
        "by_chain": {row["_id"]: row["n"] for row in by_chain},
        "multi_source": silver.count_documents({"sources.1": {"$exists": True}}),
        "with_disagreement": silver.count_documents({"currency_disagreement": True}),
        "unvalidated": silver.count_documents({"address_validated": False}),
    }
