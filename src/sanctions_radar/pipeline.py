"""Enchainement telechargement -> bronze -> silver, pour les deux sources.

Ce module est appele par le DAG Airflow **et** par le script de demonstration.
Il n'y a donc qu'une seule implementation du pipeline : ce qu'on montre au jury
est exactement ce qui tourne en production.
"""

from __future__ import annotations

import logging

from . import config, store
from .http_stream import StreamStats, fetch_bytes, iter_lines
from .model import SOURCE_OFAC, SOURCE_OPENSANCTIONS, IngestionReport, SanctionedWallet
from .sources import ofac, opensanctions

log = logging.getLogger(__name__)


def ingest_ofac(database, snapshot_date: str) -> tuple[int, IngestionReport]:
    """Telecharge la liste SDN, ecrit le bronze, puis alimente le silver."""
    stats = StreamStats()
    payload = fetch_bytes(config.OFAC_SDN_URL, stats)
    log.info("OFAC : %.2f Mo telecharges, %d coupure(s)",
             stats.bytes_read / 1e6, stats.interruptions)

    records = list(ofac.iter_crypto_records(payload))
    written = store.write_bronze(
        database, config.COLL_BRONZE_OFAC,
        ((record.get("uid") or f"entite-{i}", record)
         for i, record in enumerate(records)),
        snapshot_date,
    )
    log.info("OFAC : %d entites brutes en bronze (%d ecritures)",
             len(records), written)

    wallets, report = ofac.parse_sdn_xml(payload)
    outcome = store.upsert_wallets(database, wallets)
    log.info("OFAC : %d portefeuilles -> %s", len(wallets), outcome)

    return len(wallets), IngestionReport(
        source=SOURCE_OFAC,
        bytes_read=stats.bytes_read,
        records_seen=report.records_seen,
        wallets_kept=report.wallets_kept,
        rejected_unknown_chain=report.rejected_unknown_chain,
        rejected_empty=report.rejected_empty,
        disagreements=report.disagreements,
        interruptions=stats.interruptions,
        duration_s=report.duration_s,
        notes=(f"bronze_ecrit={written}", f"silver={outcome}"),
    )


def ingest_opensanctions(database, snapshot_date: str) -> tuple[int, IngestionReport]:
    """Lit le flux OpenSanctions en streaming, ecrit le bronze, puis le silver.

    Le flux fait 350 Mo. On ne le pose jamais sur disque : on le traverse une
    seule fois, en gardant au fil de l'eau les seules entites `CryptoWallet`
    (environ 2 700, moins de 1 Mo).
    """
    stats = StreamStats()
    counters: dict = {}
    entities = list(opensanctions.iter_crypto_entities(
        iter_lines(config.OPENSANCTIONS_URL, stats), counters))
    log.info("OpenSanctions : %.1f Mo lus, %d entites, %d portefeuilles, %d coupure(s)",
             stats.bytes_read / 1e6, counters.get("records", 0),
             len(entities), stats.interruptions)

    written = store.write_bronze(
        database, config.COLL_BRONZE_OPENSANCTIONS,
        ((entity.get("id") or f"sans-id-{i}", entity)
         for i, entity in enumerate(entities)),
        snapshot_date,
    )

    wallets: list[SanctionedWallet] = []
    seen: set[tuple[str, str]] = set()
    unknown = disagreements = 0
    for entity in entities:
        produced = opensanctions.wallets_from_entity(entity)
        keys = (entity.get("properties") or {}).get("publicKey") or []
        if keys and not produced:
            unknown += len(keys)
        for wallet in produced:
            if wallet.currency_disagreement:
                disagreements += 1
            if wallet.key in seen:
                continue
            seen.add(wallet.key)
            wallets.append(wallet)

    outcome = store.upsert_wallets(database, wallets)
    log.info("OpenSanctions : %d portefeuilles -> %s", len(wallets), outcome)

    return len(wallets), IngestionReport(
        source=SOURCE_OPENSANCTIONS,
        bytes_read=stats.bytes_read,
        records_seen=counters.get("records", 0),
        wallets_kept=len(wallets),
        rejected_unknown_chain=unknown,
        rejected_empty=counters.get("unreadable", 0),
        disagreements=disagreements,
        interruptions=stats.interruptions,
        duration_s=stats.duration_s,
        notes=(f"bronze_ecrit={written}",
               f"reprise_supportee={stats.resume_supported}",
               f"silver={outcome}"),
    )


def rebuild_silver_from_bronze(database, snapshot_date: str) -> dict:
    """Reconstruit la liste de criblage a partir du bronze du jour, sans reseau.

    Sert quand un parseur est corrige : on rejoue l'interpretation sur la
    donnee deja collectee au lieu de re-telecharger 350 Mo.
    """
    wallets: list[SanctionedWallet] = []
    seen: set[tuple[str, str]] = set()

    for document in database[config.COLL_BRONZE_OFAC].find({"snapshot_date": snapshot_date}):
        produced, _ = ofac.wallets_from_record(document.get("payload") or {})
        for wallet in produced:
            if wallet.key not in seen:
                seen.add(wallet.key)
                wallets.append(wallet)

    for document in database[config.COLL_BRONZE_OPENSANCTIONS].find(
            {"snapshot_date": snapshot_date}):
        for wallet in opensanctions.wallets_from_entity(document.get("payload") or {}):
            if wallet.key not in seen:
                seen.add(wallet.key)
                wallets.append(wallet)

    return store.upsert_wallets(database, wallets)
