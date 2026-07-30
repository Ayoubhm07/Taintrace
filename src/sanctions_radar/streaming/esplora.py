"""Traduction du format Esplora (mempool.space) vers celui de blockchain.info.

POURQUOI CE MODULE EST SEPARE DU REJEU
---------------------------------------
C'est une transformation **pure** : un dictionnaire entre, un dictionnaire sort,
sans reseau, sans Kafka, sans base. La sortir du module de rejeu lui donne deux
proprietes utiles :

  * elle se teste sans aucune infrastructure ;
  * elle s'importe depuis n'importe quel environnement, y compris celui
    d'Airflow ou le client Kafka n'est pas installe.

LES DEUX FORMATS
----------------
Les deux sources decrivent la meme realite avec un vocabulaire different :

| Notion                | blockchain.info      | mempool.space (Esplora)      |
|-----------------------|----------------------|------------------------------|
| identifiant           | `hash`               | `txid`                       |
| entrees               | `inputs[].prev_out`  | `vin[].prevout`              |
| sorties               | `out[]`              | `vout[]`                     |
| adresse d'une sortie  | `addr`               | `scriptpubkey_address`       |
| confirmation          | (absent : mempool)   | `status.confirmed`           |

Le consommateur ne connait qu'un seul format. Traduire ici plutot que de lui
apprendre les deux evite de disperser la connaissance du format sur toute la
chaine.
"""

from __future__ import annotations


def esplora_vers_blockchain_info(tx: dict) -> dict:
    """Traduit une transaction Esplora vers le format du flux blockchain.info.

    Tolerante aux champs manquants : une transaction de recompense de bloc n'a
    pas d'entree precedente, et une reponse tronquee ne doit pas faire tomber
    le rejeu entier.
    """
    entrees = []
    for entree in tx.get("vin") or ():
        precedent = entree.get("prevout") or {}
        entrees.append({
            "prev_out": {
                "addr": precedent.get("scriptpubkey_address"),
                "value": int(precedent.get("value") or 0),
                "spent": True,
            }
        })

    sorties = []
    for rang, sortie in enumerate(tx.get("vout") or ()):
        sorties.append({
            "addr": sortie.get("scriptpubkey_address"),
            "value": int(sortie.get("value") or 0),
            "n": rang,
            "spent": False,
            "script": sortie.get("scriptpubkey"),
        })

    statut = tx.get("status") or {}
    return {
        "hash": tx.get("txid"),
        "time": statut.get("block_time"),
        "inputs": entrees,
        "out": sorties,
        "vin_sz": len(entrees),
        "vout_sz": len(sorties),
        # Une transaction rejouee est deja inscrite dans un bloc, contrairement
        # a celles du flux direct. On transporte le fait plutot que de le
        # deviner en aval. En cas de doute, on n'affirme pas : `False`.
        "confirmee": bool(statut.get("confirmed")),
        "hauteur_bloc": statut.get("block_height"),
    }
