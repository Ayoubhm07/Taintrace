"""Extraction des portefeuilles crypto de la liste SDN du Tresor americain.

POURQUOI LE XML ET PAS LE CSV
------------------------------
Le fichier que tout le monde utilise est `sdn.csv` (5,62 Mo). Il est piegeux :
les adresses crypto n'y ont pas de colonne, elles sont concatenees dans le
champ de texte libre `Remarks` — **et ce champ est coupe net a 1 000
caracteres**.

Mesure du 30/07/2026, faite sur le fichier reel :

| Constat                                            | CSV      | XML       |
|----------------------------------------------------|----------|-----------|
| Mentions « Digital Currency Address »              | 463      | **963**   |
| Champ `Remarks` a exactement 1 000 caracteres      | 19 lignes| sans objet|
| Adresses coupees en plein milieu                   | 11       | 0         |
| Adresses dans un champ structure                   | non      | **oui**   |

Les entites tronquees sont exactement les plus importantes du sujet, celles
qui cumulent des dizaines d'adresses : HYDRA MARKET, BLENDER.IO, GARANTEX,
CHATEX, SUEX, ISIL KHORASAN. Et la coupure ne fait pas perdre *une* adresse par
entite : elle fait perdre **tout ce qui suit le millieme caractere**.

Le CSV faisait donc perdre plus de la moitie des adresses, en silence. Le XML
(28,77 Mo, telecharge en 21,5 s) publie chaque adresse dans son propre element,
sans troncature :

    <id>
      <uid>151501</uid>
      <idType>Digital Currency Address - XBT</idType>
      <idNumber>3F6bbvS1krsc1qR8FsbTDfYQyvkMm3QvmR</idNumber>
    </id>

On lit donc le XML. Le surcout est de 23 Mo par jour ; le benefice est de ne
pas rendre un systeme de criblage qui ignore la moitie des adresses visees.

C'est la verification de somme de controle (`chains.py`) qui a revele le
probleme : des adresses Bitcoin annoncees par OFAC echouaient au controle.
"""

from __future__ import annotations

import io
import time
import xml.etree.ElementTree as ElementTree
from collections.abc import Iterator

from .. import chains, config
from ..http_stream import StreamStats, fetch_bytes
from ..model import SOURCE_OFAC, IngestionReport, SanctionedWallet

# Prefixe du champ `idType` qui designe une adresse de portefeuille.
# La devise suit le tiret : « Digital Currency Address - XBT ».
CRYPTO_ID_PREFIX = "Digital Currency Address"


def _local(tag: str) -> str:
    """Retire l'espace de noms d'un nom de balise.

    OFAC a deja change l'URI de son espace de noms par le passe. Raisonner sur
    le nom local plutot que sur l'URI complete evite que l'ingestion casse le
    jour ou ils le changent a nouveau.
    """
    return tag.rsplit("}", 1)[-1]


def _entry_to_record(entry: ElementTree.Element) -> dict | None:
    """Convertit un `<sdnEntry>` en dictionnaire, ou None s'il n'a aucune adresse.

    Le dictionnaire produit est ce qui part en couche bronze : structure, mais
    non interprete. On n'y decide pas encore de quelle chaine il s'agit.
    """
    record: dict = {"uid": None, "name": None, "sdn_type": None,
                    "programs": [], "addresses": []}
    names: list[str] = []

    for child in entry:
        tag = _local(child.tag)
        text = (child.text or "").strip()
        if tag == "uid":
            record["uid"] = text
        elif tag in ("firstName", "lastName") and text:
            names.append(text)
        elif tag == "sdnType":
            record["sdn_type"] = text
        elif tag == "programList":
            record["programs"] = [
                (program.text or "").strip()
                for program in child if (program.text or "").strip()
            ]
        elif tag == "idList":
            for identifier in child:
                id_type = id_number = ""
                for field in identifier:
                    field_tag = _local(field.tag)
                    if field_tag == "idType":
                        id_type = (field.text or "").strip()
                    elif field_tag == "idNumber":
                        id_number = (field.text or "").strip()
                if not id_type.startswith(CRYPTO_ID_PREFIX) or not id_number:
                    continue
                # « Digital Currency Address - XBT » -> « XBT »
                currency = id_type[len(CRYPTO_ID_PREFIX):].lstrip(" -").strip()
                record["addresses"].append({"currency": currency,
                                            "address": id_number})

    if not record["addresses"]:
        return None
    record["name"] = " ".join(names) if names else None
    return record


def iter_crypto_records(payload: bytes) -> Iterator[dict]:
    """Rend les entites SDN qui portent au moins une adresse crypto.

    On utilise `iterparse` et on vide chaque element apres traitement : sans
    cela, l'arbre complet des 19 175 entites resterait en memoire alors qu'on
    n'en garde qu'une centaine.
    """
    context = ElementTree.iterparse(io.BytesIO(payload), events=("end",))
    for _, element in context:
        if _local(element.tag) != "sdnEntry":
            continue
        record = _entry_to_record(element)
        if record is not None:
            yield record
        # Liberation immediate : on ne relira jamais cette entite.
        element.clear()


def wallets_from_record(record: dict) -> tuple[list[SanctionedWallet], int]:
    """Transforme une entite en portefeuilles. Renvoie (portefeuilles, rejets).

    Fonction pure : aucun appel reseau, aucun acces base. C'est elle qu'on teste
    sur des entites figees, sans dependre de la disponibilite du site du Tresor.
    """
    entity_id = str(record.get("uid") or "?")
    holder = record.get("name")
    programs = tuple(record.get("programs") or ())

    out: list[SanctionedWallet] = []
    rejected = 0

    for item in record.get("addresses") or []:
        raw_address = (item.get("address") or "").strip()
        if not raw_address:
            rejected += 1
            continue
        verdict = chains.resolve_chain(item.get("currency"), raw_address)
        if verdict.chain is None:
            # Format non reconnu ou somme de controle fausse : on compte le
            # rejet plutot que de polluer la liste de criblage.
            rejected += 1
            continue
        out.append(
            SanctionedWallet(
                chain=verdict.chain,
                address=chains.canonical_address(verdict.chain, raw_address),
                source=SOURCE_OFAC,
                source_id=entity_id,
                holder=holder,
                programs=programs,
                currency_disagreement=verdict.disagreement,
                address_validated=verdict.validated,
            )
        )
    return out, rejected


def parse_sdn_xml(payload: bytes) -> tuple[list[SanctionedWallet], IngestionReport]:
    """Transforme le `sdn.xml` en portefeuilles dedupliques."""
    started = time.monotonic()
    wallets: list[SanctionedWallet] = []
    seen: set[tuple[str, str]] = set()
    records = kept = rejected = disagreements = 0

    for record in iter_crypto_records(payload):
        records += 1
        produced, record_rejected = wallets_from_record(record)
        rejected += record_rejected
        for wallet in produced:
            if wallet.currency_disagreement:
                disagreements += 1
            if wallet.key in seen:
                # Une meme adresse peut etre citee par plusieurs entites
                # co-designees. Une seule ligne suffit en sortie.
                continue
            seen.add(wallet.key)
            wallets.append(wallet)
            kept += 1

    report = IngestionReport(
        source=SOURCE_OFAC,
        bytes_read=len(payload),
        records_seen=records,
        wallets_kept=kept,
        rejected_unknown_chain=rejected,
        disagreements=disagreements,
        duration_s=time.monotonic() - started,
    )
    return wallets, report


def fetch() -> tuple[list[SanctionedWallet], IngestionReport]:
    """Telecharge la liste SDN puis la parse. Seul point d'entree reseau."""
    stats = StreamStats()
    started = time.monotonic()
    payload = fetch_bytes(config.OFAC_SDN_URL, stats)
    wallets, report = parse_sdn_xml(payload)
    return wallets, IngestionReport(
        source=report.source,
        bytes_read=stats.bytes_read or report.bytes_read,
        records_seen=report.records_seen,
        wallets_kept=report.wallets_kept,
        rejected_unknown_chain=report.rejected_unknown_chain,
        disagreements=report.disagreements,
        interruptions=stats.interruptions,
        duration_s=time.monotonic() - started,
        notes=(f"source={config.OFAC_SDN_URL}",),
    )
