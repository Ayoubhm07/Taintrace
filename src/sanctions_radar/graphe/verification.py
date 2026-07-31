"""Verification d'une adresse avant d'accepter un paiement.

A QUOI SERT CE MODULE — ET POURQUOI IL EXISTE
----------------------------------------------
Le graphe et les pourcentages sont des outils d'analyste. Une entreprise qui
encaisse du bitcoin n'a que faire d'un graphe : elle a besoin d'une reponse
**avant** d'accepter le paiement, en quelques secondes, sous une forme qu'un
comptable comprend.

Ce module repond a une seule question :

    « Ce client peut-il me payer, oui ou non ? »

TROIS NIVEAUX DE REPONSE, TROIS COUTS
--------------------------------------
| Niveau | Ce qu'on interroge | Duree | Ce qu'il detecte |
|--------|--------------------|-------|------------------|
| 1 | la liste de sanctions en memoire | < 1 ms | le client EST sanctionne |
| 2 | les contaminations deja calculees | ~5 ms | le client est deja connu de nous |
| 3 | l'historique de l'adresse, en direct | ~3 s | tout le reste |

Les deux premiers niveaux suffisent dans la majorite des cas. Le troisieme
n'est declenche que pour une adresse jamais vue — et c'est lui qui fait la
difference avec un simple criblage de liste.

CE QUE CE MODULE NE PROMET PAS
-------------------------------
Il ne dit **jamais** « cette adresse est propre ». Il dit « je n'ai rien
trouve ». La nuance n'est pas rhetorique : notre graphe couvre 14 100 adresses,
la blockchain en compte des centaines de millions. Affirmer la proprete
demanderait d'indexer la chaine entiere.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .. import config
from ..streaming.historique import HistoriqueIndisponible, Recuperateur
from .explorateur import transaction_depuis_flux
from .taint import ratio_contamination

log = logging.getLogger(__name__)

# Verdicts, du plus grave au plus anodin.
REFUS = "REFUS"                    # l'adresse est sanctionnee : illegal
ALERTE = "ALERTE"                  # forte contamination : blocage recommande
VIGILANCE = "VIGILANCE"            # contamination moderee : enquete
RIEN_TROUVE = "RIEN_TROUVE"        # aucun lien detecte, ce qui n'est pas « propre »
INDETERMINE = "INDETERMINE"        # on n'a pas pu verifier (source injoignable)

# Seuil au-dela duquel on recommande le blocage plutot que l'enquete.
SEUIL_ALERTE = 0.50
SEUIL_VIGILANCE = 0.001


@dataclass
class Verdict:
    """Reponse rendue a l'entreprise qui s'apprete a encaisser."""

    adresse: str
    verdict: str
    part: float = 0.0
    motif: str = ""
    detenteur: str | None = None
    saut: int | None = None
    chemin: tuple[str, ...] = ()
    niveau_atteint: int = 1
    duree_ms: float = 0.0
    sources_contaminees: list[dict] = field(default_factory=list)

    @property
    def encaissable(self) -> bool:
        """Peut-on accepter ce paiement sans intervention humaine ?"""
        return self.verdict in (RIEN_TROUVE,)

    def as_dict(self) -> dict:
        return {
            "adresse": self.adresse,
            "verdict": self.verdict,
            "encaissable": self.encaissable,
            "part_contaminee_pourcent": round(self.part * 100, 4),
            "motif": self.motif,
            "detenteur": self.detenteur,
            "saut": self.saut,
            "chemin": list(self.chemin),
            "niveau_atteint": self.niveau_atteint,
            "duree_ms": round(self.duree_ms, 1),
            "sources_contaminees": self.sources_contaminees,
            "verifie_a": datetime.now(timezone.utc),
        }


def _niveau_1_liste_officielle(database, adresse: str) -> Verdict | None:
    """L'adresse figure-t-elle sur une liste de sanctions ? Reponse immediate."""
    document = database[config.COLL_SILVER_WALLETS].find_one(
        {"chain": config.CHAINE_SURVEILLEE, "address": adresse},
        {"holders": 1, "programs": 1, "sources": 1, "_id": 0})
    if not document:
        return None
    detenteurs = document.get("holders") or []
    programmes = document.get("programs") or []
    return Verdict(
        adresse=adresse,
        verdict=REFUS,
        part=1.0,
        detenteur=detenteurs[0] if detenteurs else None,
        saut=0,
        niveau_atteint=1,
        motif=(f"Adresse inscrite sur une liste de sanctions "
               f"({', '.join(document.get('sources') or []) or 'source inconnue'})"
               f"{'. Programmes : ' + ', '.join(programmes) if programmes else ''}. "
               f"Toute transaction est interdite."),
    )


def _niveau_2_contaminations_connues(database, adresse: str) -> Verdict | None:
    """L'adresse a-t-elle deja ete calculee comme contaminee ?"""
    document = database[config.COLL_CONTAMINATIONS].find_one(
        {"adresse": adresse}, {"_id": 0})
    if not document or document.get("sanctionnee"):
        return None
    part = float(document.get("part") or 0.0)
    if part < SEUIL_VIGILANCE:
        return None

    grave = part >= SEUIL_ALERTE
    return Verdict(
        adresse=adresse,
        verdict=ALERTE if grave else VIGILANCE,
        part=part,
        detenteur=document.get("detenteur"),
        saut=document.get("saut"),
        chemin=tuple(document.get("chemin") or ()),
        niveau_atteint=2,
        motif=(f"{part * 100:.2f} % des fonds recus par cette adresse sont "
               f"tracables jusqu'a une adresse sanctionnee, a "
               f"{document.get('saut')} transaction(s) de distance."),
    )


def _niveau_3_verification_directe(database, adresse: str,
                                   recuperateur: Recuperateur) -> Verdict:
    """Adresse inconnue : on va chercher son historique et on calcule.

    C'est ce niveau qui distingue ce projet d'un simple criblage de liste. On
    recupere les transactions qui ont **credite** cette adresse, on regarde qui
    les a alimentees, et on applique la meme regle du haircut.
    """
    contaminees = _charger_parts_connues(database)

    try:
        brutes, source = recuperateur.transactions_de(adresse)
    except HistoriqueIndisponible as echec:
        return Verdict(adresse=adresse, verdict=INDETERMINE, niveau_atteint=3,
                       motif=f"Historique indisponible : {echec}")

    if not brutes:
        return Verdict(
            adresse=adresse, verdict=RIEN_TROUVE, niveau_atteint=3,
            motif="Aucune transaction connue pour cette adresse. "
                  "Absence de lien detecte, ce qui ne vaut pas garantie.")

    part_max = 0.0
    meilleur_txid = None
    sources: list[dict] = []

    for brute in brutes:
        transaction = transaction_depuis_flux(brute)
        if transaction is None:
            continue
        # On ne s'interesse qu'aux transactions qui ont credite l'adresse.
        if not any(m.adresse == adresse for m in transaction.sorties):
            continue
        ratio = ratio_contamination(transaction, contaminees)
        if ratio <= 0:
            continue
        for entree in transaction.entrees:
            part_entree = contaminees.get(entree.adresse, 0.0)
            if part_entree > 0:
                sources.append({
                    "adresse_source": entree.adresse,
                    "part_source_pourcent": round(part_entree * 100, 2),
                    "montant_satoshi": entree.valeur,
                    "txid": transaction.txid,
                })
        if ratio > part_max:
            part_max, meilleur_txid = ratio, transaction.txid

    if part_max < SEUIL_VIGILANCE:
        return Verdict(
            adresse=adresse, verdict=RIEN_TROUVE, niveau_atteint=3,
            motif=f"{len(brutes)} transaction(s) examinees via {source}. "
                  f"Aucun lien avec une adresse sanctionnee connue. "
                  f"Absence de lien detecte, ce qui ne vaut pas garantie.")

    grave = part_max >= SEUIL_ALERTE
    return Verdict(
        adresse=adresse,
        verdict=ALERTE if grave else VIGILANCE,
        part=part_max,
        niveau_atteint=3,
        chemin=(meilleur_txid,) if meilleur_txid else (),
        sources_contaminees=sources[:10],
        motif=(f"Verification directe via {source} : {part_max * 100:.2f} % des "
               f"fonds recus proviennent d'adresses deja identifiees comme "
               f"contaminees."),
    )


def _charger_parts_connues(database) -> dict[str, float]:
    """Charge en memoire toutes les parts contaminees deja calculees.

    Quelques milliers d'entrees, soit moins d'un megaoctet : le meme choix
    qu'au criblage temps reel, et pour la meme raison — un test d'appartenance
    a temps constant vaut mieux qu'une requete par transaction.
    """
    parts = {d["adresse"]: float(d.get("part") or 0.0)
             for d in database[config.COLL_CONTAMINATIONS].find(
                 {}, {"adresse": 1, "part": 1, "_id": 0})}
    # Les adresses sanctionnees comptent pour 1, meme si le graphe n'a pas
    # encore ete construit.
    for document in database[config.COLL_SILVER_WALLETS].find(
            {"chain": config.CHAINE_SURVEILLEE}, {"address": 1, "_id": 0}):
        parts[document["address"]] = 1.0
    return parts


def verifier(database, adresse: str,
             verification_directe: bool = True,
             recuperateur: Recuperateur | None = None) -> Verdict:
    """Rend un verdict sur une adresse. C'est LE point d'entree du produit.

    `verification_directe=False` limite aux deux premiers niveaux : reponse en
    quelques millisecondes, sans appel reseau. C'est le mode qu'un site
    marchand utiliserait a chaque paiement.
    """
    import time
    debut = time.perf_counter()
    adresse = (adresse or "").strip()

    if not adresse:
        return Verdict(adresse=adresse, verdict=INDETERMINE,
                       motif="Adresse vide.")

    verdict = _niveau_1_liste_officielle(database, adresse)
    if verdict is None:
        verdict = _niveau_2_contaminations_connues(database, adresse)
    if verdict is None and verification_directe:
        verdict = _niveau_3_verification_directe(
            database, adresse, recuperateur or Recuperateur())
    if verdict is None:
        verdict = Verdict(
            adresse=adresse, verdict=RIEN_TROUVE, niveau_atteint=2,
            motif="Adresse absente des listes de sanctions et du graphe de "
                  "contamination. Absence de lien detecte, ce qui ne vaut pas "
                  "garantie.")

    verdict.duree_ms = (time.perf_counter() - debut) * 1000
    return verdict
