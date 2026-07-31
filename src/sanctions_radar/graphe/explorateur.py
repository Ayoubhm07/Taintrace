"""Construction du graphe : exploration bornee, guidee par la contamination.

LE PROBLEME DE COUT
-------------------
Mesures du 30/07/2026 sur blockstream.info :

| Constat | Valeur |
|---|---|
| Facteur de branchement (beneficiaires par adresse) | **9,5** |
| Debit soutenable (latence, pas quota) | 0,26 appel/s |
| Saut 1 depuis 3 adresses sanctionnees | 32 adresses — 2 min |
| Saut 2 | ~304 adresses — 20 min |
| Saut 3 | ~2 888 adresses — **3,1 heures** |

Une exploration aveugle en largeur est donc hors de portee d'une demonstration.
Et elle serait de toute facon inutile : la plupart de ces 2 888 adresses ne
recoivent que quelques milliers de satoshis contamines.

LA PARADE : EXPLORER DANS L'ORDRE OU UN ANALYSTE TRAVAILLE
------------------------------------------------------------
A chaque saut, on propage la contamination sur ce qu'on connait deja, puis on
ne poursuit que les adresses portant le plus de **valeur contaminee**. Ce n'est
pas une optimisation de performance greffee apres coup : c'est la question
metier elle-meme. Un enqueteur suit l'argent, il ne suit pas des adresses au
hasard.

Consequence directe : ce qu'on abandonne au plafond est toujours ce qui porte
le moins d'argent sale, et on peut le dire au jury sans rougir.

LE CACHE
--------
L'historique d'une adresse sanctionnee ne change quasiment jamais — c'est le
principe d'un gel d'avoirs. Chaque reponse est donc conservee dans MongoDB.
Une seconde execution ne redemande rien au reseau, ce qui rend la
demonstration reproductible en quelques secondes au lieu de vingt minutes.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

from .. import config
from ..streaming.historique import HistoriqueIndisponible, Recuperateur
from .modele import Graphe, Mouvement, Transaction
from .taint import SEUIL_DEFAUT, Propagation, propager

log = logging.getLogger(__name__)


def transaction_depuis_flux(brut: dict) -> Transaction | None:
    """Traduit une transaction du format interne vers le modele du graphe.

    Fonction pure. Renvoie None si la transaction est inexploitable, plutot que
    de lever : une reponse partielle ne doit pas interrompre une exploration de
    vingt minutes.

    Les mouvements sans adresse resolue sont ecartes : une sortie `OP_RETURN`
    ne recoit rien, et une entree dont on ignore l'origine ne peut porter
    aucune contamination.
    """
    if not isinstance(brut, dict):
        return None
    txid = brut.get("hash") or brut.get("txid")
    if not txid:
        return None

    entrees = []
    for entree in brut.get("inputs") or ():
        precedent = (entree or {}).get("prev_out") or {}
        adresse = precedent.get("addr")
        if adresse:
            entrees.append(Mouvement(str(adresse), int(precedent.get("value") or 0)))

    sorties = []
    for sortie in brut.get("out") or ():
        adresse = (sortie or {}).get("addr")
        if adresse:
            sorties.append(Mouvement(str(adresse), int(sortie.get("value") or 0)))

    if not entrees and not sorties:
        return None
    horodatage = brut.get("time")
    return Transaction(
        txid=str(txid),
        entrees=tuple(entrees),
        sorties=tuple(sorties),
        horodatage=int(horodatage) if isinstance(horodatage, int) else None,
    )


class CacheAdresses:
    """Conserve dans MongoDB l'historique deja telecharge.

    Sans ce cache, chaque execution du graphe recoute vingt minutes de reseau.
    Avec, la seconde execution ne demande plus rien.
    """

    def __init__(self, database, duree_validite_jours: int = 7):
        self.collection = database[config.COLL_CACHE_HISTORIQUE]
        self.duree = timedelta(days=duree_validite_jours)
        self.lectures_cache = 0
        self.appels_reseau = 0

    def assurer_index(self) -> None:
        self.collection.create_index("adresse", unique=True, name="uq_adresse")

    def _frais(self, document: dict) -> bool:
        recupere = document.get("recupere_a")
        if not isinstance(recupere, datetime):
            return False
        if recupere.tzinfo is None:
            recupere = recupere.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - recupere < self.duree

    def transactions_de(self, adresse: str,
                        recuperateur: Recuperateur) -> list[dict]:
        """Renvoie l'historique d'une adresse, depuis le cache ou le reseau."""
        document = self.collection.find_one({"adresse": adresse})
        if document and self._frais(document):
            self.lectures_cache += 1
            return document.get("transactions") or []

        transactions, source = recuperateur.transactions_de(adresse)
        self.appels_reseau += 1
        self.collection.update_one(
            {"adresse": adresse},
            {"$set": {"adresse": adresse,
                      "transactions": transactions,
                      "source": source,
                      "recupere_a": datetime.now(timezone.utc)}},
            upsert=True,
        )
        return transactions


@dataclass
class RapportExploration:
    """Ce que l'exploration a coute et ce qu'elle a laisse de cote."""

    adresses_interrogees: int = 0
    lectures_cache: int = 0
    appels_reseau: int = 0
    transactions_ajoutees: int = 0
    adresses_ecartees_plafond: int = 0
    duree_s: float = 0.0
    interrompue: str | None = None
    par_saut: list[dict] = field(default_factory=list)

    def as_dict(self) -> dict:
        return {
            "adresses_interrogees": self.adresses_interrogees,
            "lectures_cache": self.lectures_cache,
            "appels_reseau": self.appels_reseau,
            "transactions_ajoutees": self.transactions_ajoutees,
            "adresses_ecartees_plafond": self.adresses_ecartees_plafond,
            "duree_s": round(self.duree_s, 1),
            "interrompue": self.interrompue,
            "par_saut": self.par_saut,
        }


def explorer(cache: CacheAdresses,
             semences: set[str],
             sauts: int,
             plafond_par_saut: int = 60,
             seuil: float = SEUIL_DEFAUT,
             pause_s: float = 0.3,
             recuperateur: Recuperateur | None = None
             ) -> tuple[Graphe, Propagation, RapportExploration]:
    """Construit le graphe en suivant l'argent contamine, sur `sauts` niveaux.

    Renvoie (graphe, propagation finale, rapport). Le rapport dit combien
    d'adresses ont ete ecartees par le plafond : sans ce chiffre, on laisserait
    croire que le parcours est exhaustif alors qu'il est borne.
    """
    debut = time.monotonic()
    recuperateur = recuperateur or Recuperateur()
    graphe = Graphe()
    rapport = RapportExploration()

    frontiere = set(semences)
    deja_interrogees: set[str] = set()

    for saut in range(1, sauts + 1):
        if not frontiere:
            break
        a_interroger = sorted(frontiere - deja_interrogees)
        log.info("saut %d : %d adresses a interroger", saut, len(a_interroger))

        for adresse in a_interroger:
            try:
                brutes = cache.transactions_de(adresse, recuperateur)
            except HistoriqueIndisponible as echec:
                # On garde ce qui a ete construit : un graphe partiel vaut mieux
                # qu'une exception qui perd vingt minutes de travail.
                rapport.interrompue = str(echec)
                log.error("exploration interrompue : %s", echec)
                brutes = []
                deja_interrogees.add(adresse)
                break
            deja_interrogees.add(adresse)
            rapport.adresses_interrogees += 1
            for brute in brutes:
                transaction = transaction_depuis_flux(brute)
                if transaction is not None and graphe.ajouter(transaction):
                    rapport.transactions_ajoutees += 1
            if pause_s:
                time.sleep(pause_s)

        # On propage sur ce qu'on connait, puis on choisit la suite.
        propagation = propager(graphe, semences, sauts=saut, seuil=seuil)
        atteintes = [c for c in propagation.contaminations.values()
                     if c.saut == saut and c.adresse not in deja_interrogees]
        # L'ordre : la valeur contaminee d'abord. C'est la question metier.
        atteintes.sort(key=lambda c: (c.valeur_contaminee, c.part), reverse=True)

        retenues = atteintes[:plafond_par_saut]
        rapport.adresses_ecartees_plafond += max(0, len(atteintes) - plafond_par_saut)
        rapport.par_saut.append({
            "saut": saut,
            "adresses_atteintes": len(atteintes),
            "adresses_poursuivies": len(retenues),
            "transactions_connues": len(graphe),
        })
        frontiere = {c.adresse for c in retenues}

        if rapport.interrompue:
            break

    propagation = propager(graphe, semences, sauts=sauts, seuil=seuil)
    rapport.lectures_cache = cache.lectures_cache
    rapport.appels_reseau = cache.appels_reseau
    rapport.duree_s = time.monotonic() - debut
    return graphe, propagation, rapport
