"""Demonstration reproductible de la phase 1.

Fait tourner le pipeline complet hors d'Airflow, contre le meme MongoDB, et
affiche ce qui est reellement entre en base. C'est le script a lancer devant un
jury : il ne raconte rien qu'il n'ait mesure.

    # depuis l'hote, la pile etant demarree :
    docker compose exec airflow-scheduler python /opt/airflow/scripts/demo_phase1.py

    # ou depuis la machine, si MONGO_URI pointe sur localhost :
    set MONGO_URI=mongodb://localhost:27017
    python scripts/demo_phase1.py

Options :
    --idempotence   rejoue l'ingestion une seconde fois pour prouver l'absence
                    de doublon (la deuxieme passe ne doit rien creer)
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sanctions_radar import config, pipeline, store  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s  %(message)s",
                    datefmt="%H:%M:%S")


def _titre(texte: str) -> None:
    print(f"\n{'=' * 70}\n{texte}\n{'=' * 70}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--idempotence", action="store_true",
                        help="rejoue l'ingestion pour prouver l'absence de doublon")
    args = parser.parse_args()

    snapshot = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    _titre(f"Sanctions Radar — demonstration phase 1 ({snapshot})")
    print(f"  MongoDB       : {config.MONGO_URI} / base {config.MONGO_DB}")
    print(f"  source OFAC   : {config.OFAC_SDN_URL}")
    print(f"  source OpenS. : {config.OPENSANCTIONS_URL}")

    with store.connect() as client:
        database = client[config.MONGO_DB]
        store.ensure_indexes(database)
        print("\n  index crees (dont l'index unique (chaine, adresse))")

        _titre("1. Ingestion OFAC — liste SDN au format XML")
        depart = time.monotonic()
        _, rapport_ofac = pipeline.ingest_ofac(database, snapshot)
        for cle, valeur in rapport_ofac.as_dict().items():
            print(f"    {cle:<24} {valeur}")

        _titre("2. Ingestion OpenSanctions — collection `sanctions`")
        _, rapport_os = pipeline.ingest_opensanctions(database, snapshot)
        for cle, valeur in rapport_os.as_dict().items():
            print(f"    {cle:<24} {valeur}")

        _titre("3. Liste de criblage constituee")
        resume = store.summarise(database)
        print(f"    portefeuilles           : {resume['total_wallets']}")
        print(f"    cites par les 2 sources : {resume['multi_source']}")
        print(f"    incoherences declarees  : {resume['with_disagreement']}")
        print(f"    non verifiables         : {resume['unvalidated']}")
        print("\n    repartition par chaine :")
        for chaine, nombre in list(resume["by_chain"].items())[:12]:
            print(f"      {chaine:<8} {nombre}")

        _titre("4. Le criblage en pratique")
        adresses_btc = store.load_screening_set(database, "BTC")
        print(f"    ensemble Bitcoin charge en memoire : {len(adresses_btc)} adresses")
        # Un ensemble Python teste l'appartenance en temps constant : c'est
        # pour cela qu'aucune base de donnees n'est interrogee par transaction.
        echantillon = next(iter(adresses_btc))
        debut = time.perf_counter()
        for _ in range(1_000_000):
            _ = echantillon in adresses_btc
        ecoule = time.perf_counter() - debut
        print(f"    1 000 000 tests d'appartenance en {ecoule:.3f} s "
              f"({1_000_000 / ecoule / 1e6:.1f} millions/s)")
        print(f"    exemple d'adresse sanctionnee : {echantillon}")

        if args.idempotence:
            _titre("5. Preuve d'idempotence — seconde passe sur la meme journee")
            avant = store.summarise(database)["total_wallets"]
            pipeline.ingest_ofac(database, snapshot)
            pipeline.ingest_opensanctions(database, snapshot)
            apres = store.summarise(database)["total_wallets"]
            print(f"    avant : {avant} portefeuilles")
            print(f"    apres : {apres} portefeuilles")
            verdict = "AUCUN DOUBLON" if avant == apres else "DOUBLONS CREES"
            print(f"    -> {verdict}")
            if avant != apres:
                return 1

        print(f"\n  duree totale : {time.monotonic() - depart:.1f} s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
