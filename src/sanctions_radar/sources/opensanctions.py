"""Extraction des portefeuilles crypto du flux OpenSanctions.

QUELLE COLLECTION, ET POURQUOI CELLE-LA
---------------------------------------
OpenSanctions publie plusieurs collections. Mesures du 29/07/2026 :

| Collection  | Entites   | entities.ftm.json | Contenu                                  |
|-------------|-----------|-------------------|------------------------------------------|
| `default`   | 4 395 061 | 2,65 Go           | sanctions **+ PEP + registres + veille** |
| `sanctions` |   291 385 | 350 Mo            | uniquement des regimes de sanctions      |

On consomme `sanctions`. Cribler un paiement contre un elu etranger parce
qu'il figure dans une liste de personnes politiquement exposees produirait un
faux positif par construction : etre PEP n'est pas etre sanctionne. Au passage
la collection est 7,5 fois plus legere, ce qui compte sur une machine a 13 Go
de disque libre.

LE FORMAT
---------
Un objet JSON par ligne, au standard FollowTheMoney. Les portefeuilles portent
`"schema": "CryptoWallet"` et rangent l'adresse dans `properties.publicKey`.

Mesure du 29/07/2026 : 2 706 portefeuilles sur 291 385 entites, dont
**1 303 sans champ `currency`** (48 %). D'ou le repli sur la detection par
format d'adresse, dans `chains.py`.
"""

from __future__ import annotations

import json
import time
from collections.abc import Iterator

from .. import chains, config
from ..http_stream import StreamStats, iter_lines
from ..model import SOURCE_OPENSANCTIONS, IngestionReport, SanctionedWallet

FTM_CRYPTO_SCHEMA = "CryptoWallet"


def _first(values) -> str | None:
    """FollowTheMoney stocke toutes les proprietes en listes, meme uniques."""
    if isinstance(values, list) and values:
        return str(values[0])
    if isinstance(values, str) and values:
        return values
    return None


def wallets_from_entity(entity: dict) -> list[SanctionedWallet]:
    """Convertit une entite FollowTheMoney en portefeuilles sanctionnes.

    Fonction pure, testable sur un dictionnaire fige. Une entite peut porter
    plusieurs cles publiques : chacune devient une ligne.
    """
    if entity.get("schema") != FTM_CRYPTO_SCHEMA:
        return []

    props = entity.get("properties") or {}
    public_keys = props.get("publicKey") or []
    if isinstance(public_keys, str):
        public_keys = [public_keys]

    declared = _first(props.get("currency"))
    holder = _first(props.get("holder"))
    entity_id = str(entity.get("id") or "?")
    datasets = tuple(str(d) for d in (entity.get("datasets") or []))
    topics = tuple(str(t) for t in (props.get("topics") or []))

    out: list[SanctionedWallet] = []
    for raw_address in public_keys:
        raw_address = str(raw_address).strip()
        if not raw_address:
            continue
        verdict = chains.resolve_chain(declared, raw_address)
        if verdict.chain is None:
            continue
        out.append(
            SanctionedWallet(
                chain=verdict.chain,
                address=chains.canonical_address(verdict.chain, raw_address),
                source=SOURCE_OPENSANCTIONS,
                source_id=entity_id,
                holder=holder,
                programs=topics,
                datasets=datasets,
                currency_disagreement=verdict.disagreement,
                address_validated=verdict.validated,
            )
        )
    return out


def iter_crypto_entities(lines, counters: dict | None = None) -> Iterator[dict]:
    """Rend les seules entites `CryptoWallet` d'un flux FollowTheMoney.

    C'est ce qui part en couche bronze : le JSON brut publie par OpenSanctions.
    On ne construit jamais la liste complete des 291 385 entites en memoire :
    on lit ligne a ligne et on ne retient que les ~2 700 portefeuilles, soit
    moins de 1 Mo. C'est ce qui rend l'operation possible sur cette machine
    sans Spark ni fichier temporaire.

    `counters` recoit, si fourni, les compteurs `records` et `unreadable`.
    """
    counters = counters if counters is not None else {}
    counters.setdefault("records", 0)
    counters.setdefault("unreadable", 0)

    for raw in lines:
        if not raw.strip():
            continue
        counters["records"] += 1
        try:
            entity = json.loads(raw)
        except (ValueError, UnicodeDecodeError):
            # Une ligne illisible n'arrete pas l'ingestion, mais elle est
            # comptee : un flux qui se met a produire du JSON casse doit se
            # voir dans le rapport, pas disparaitre.
            counters["unreadable"] += 1
            continue
        if entity.get("schema") == FTM_CRYPTO_SCHEMA:
            yield entity


def parse_stream(lines) -> tuple[list[SanctionedWallet], IngestionReport]:
    """Parcourt un flux FollowTheMoney et en tire les portefeuilles dedupliques."""
    started = time.monotonic()
    wallets: list[SanctionedWallet] = []
    seen: set[tuple[str, str]] = set()
    counters: dict = {}
    kept = unknown = empty = disagreements = 0

    for entity in iter_crypto_entities(lines, counters):
        keys = (entity.get("properties") or {}).get("publicKey") or []
        produced = wallets_from_entity(entity)
        if not keys:
            empty += 1
        elif not produced:
            unknown += len(keys)

        for wallet in produced:
            if wallet.currency_disagreement:
                disagreements += 1
            if wallet.key in seen:
                continue
            seen.add(wallet.key)
            wallets.append(wallet)
            kept += 1

    report = IngestionReport(
        source=SOURCE_OPENSANCTIONS,
        records_seen=counters.get("records", 0),
        wallets_kept=kept,
        rejected_unknown_chain=unknown,
        rejected_empty=empty + counters.get("unreadable", 0),
        disagreements=disagreements,
        duration_s=time.monotonic() - started,
    )
    return wallets, report


def fetch() -> tuple[list[SanctionedWallet], IngestionReport]:
    """Lit le flux OpenSanctions en direct, en survivant aux coupures reseau."""
    stats = StreamStats()
    started = time.monotonic()
    wallets, report = parse_stream(iter_lines(config.OPENSANCTIONS_URL, stats))
    merged = IngestionReport(
        source=report.source,
        bytes_read=stats.bytes_read,
        records_seen=report.records_seen,
        wallets_kept=report.wallets_kept,
        rejected_unknown_chain=report.rejected_unknown_chain,
        rejected_empty=report.rejected_empty,
        disagreements=report.disagreements,
        interruptions=stats.interruptions,
        duration_s=time.monotonic() - started,
        notes=(
            f"source={config.OPENSANCTIONS_URL}",
            f"reprise_supportee={stats.resume_supported}",
        ),
    )
    return wallets, merged
