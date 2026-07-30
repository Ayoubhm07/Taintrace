"""Mesure du debit et de la latence, exigee par le cahier des charges.

PRINCIPE : ON MESURE, ON N'ESTIME PAS
--------------------------------------
La latence est calculee entre deux instants pris **sur la meme machine** :
`recu_a`, pose par le producteur a la reception du message WebSocket, et
l'instant ou le consommateur a fini de traiter la transaction. Les deux
horloges etant celles du meme hote, la difference est exacte — pas besoin de
synchronisation d'horloges entre machines.

Ce qu'elle mesure exactement : le temps que **notre chaine** met a traiter une
transaction, de son entree dans le producteur a la fin du criblage. Elle
n'inclut pas le trajet depuis le reseau Bitcoin, qu'on ne peut pas connaitre.
C'est la seule latence honnete qu'on puisse annoncer.

Le 95e centile plutot que la moyenne : une moyenne cache les a-coups. Dire
« 95 % des transactions sont traitees en moins de X ms » decrit ce que vit
reellement le systeme.
"""

from __future__ import annotations

import time
from collections import deque
from dataclasses import dataclass, field


def centile(valeurs: list[float], rang: float) -> float:
    """Centile par interpolation lineaire, sans dependance externe.

    `rang` est exprime entre 0 et 1. Renvoie 0.0 sur une liste vide plutot que
    de lever : une metrique absente ne doit pas faire tomber le consommateur.
    """
    if not valeurs:
        return 0.0
    triees = sorted(valeurs)
    if len(triees) == 1:
        return triees[0]
    position = rang * (len(triees) - 1)
    bas = int(position)
    haut = min(bas + 1, len(triees) - 1)
    poids = position - bas
    return triees[bas] * (1 - poids) + triees[haut] * poids


@dataclass
class Compteurs:
    """Metriques du consommateur, sur une fenetre glissante.

    La fenetre est bornee (`deque` a taille maximale) : sans cela, un
    consommateur qui tourne une semaine accumulerait des millions de mesures en
    memoire pour calculer un centile.
    """

    fenetre: int = 5000
    # Duree, en secondes, de la fenetre « etat courant ». Soixante secondes
    # couvrent environ 300 transactions au debit mesure : assez pour un p95
    # significatif, assez court pour oublier un incident termine.
    fenetre_recente_s: int = 60
    # Chaque mesure est datee : c'est ce qui permet de distinguer « la latence
    # sur les 5 000 dernieres transactions » de « la latence en ce moment ».
    # Voir `instantane()` pour la raison de cette distinction.
    latences_s: deque = field(default_factory=lambda: deque(maxlen=5000))
    traitees: int = 0
    alertes: int = 0
    messages_illisibles: int = 0
    demarre_a: float = field(default_factory=time.monotonic)
    _dernier_instantane: float = field(default_factory=time.monotonic)
    _traitees_au_dernier: int = 0

    def __post_init__(self):
        if self.latences_s.maxlen != self.fenetre:
            self.latences_s = deque(maxlen=self.fenetre)

    def enregistrer(self, latence_s: float, a_declenche_alerte: bool) -> None:
        self.traitees += 1
        self.latences_s.append((time.monotonic(), latence_s))
        if a_declenche_alerte:
            self.alertes += 1

    def _valeurs(self, depuis_s: float | None = None) -> list[float]:
        """Latences de la fenetre, eventuellement restreintes aux N dernieres secondes."""
        if depuis_s is None:
            return [latence for _, latence in self.latences_s]
        limite = time.monotonic() - depuis_s
        return [latence for instant, latence in self.latences_s if instant >= limite]

    @property
    def duree_s(self) -> float:
        return time.monotonic() - self.demarre_a

    @property
    def debit_moyen_tx_s(self) -> float:
        duree = self.duree_s
        return self.traitees / duree if duree > 0 else 0.0

    def debit_instantane_tx_s(self) -> float:
        """Debit depuis la derniere photographie. Reflete l'etat courant.

        ATTENTION : cette methode **consomme** la fenetre — elle deplace le
        repere. L'appeler deux fois de suite renvoie 0 la seconde fois, ce qui
        est correct (rien ne s'est passe entre les deux appels) mais piegeux.
        Un seul appelant doit l'utiliser : `instantane()`. Les autres passent
        par le dictionnaire qu'il renvoie.
        """
        maintenant = time.monotonic()
        ecart = maintenant - self._dernier_instantane
        delta = self.traitees - self._traitees_au_dernier
        self._dernier_instantane = maintenant
        self._traitees_au_dernier = self.traitees
        return delta / ecart if ecart > 0 else 0.0

    def instantane(self) -> dict:
        """Photographie des metriques, prete a etre journalisee ou stockee.

        Appel **destructif** pour le debit instantane : voir ci-dessus. Prenez
        la photographie une fois, puis reutilisez le dictionnaire.

        POURQUOI DEUX LATENCES p95, ET NON UNE
        ---------------------------------------
        Constat du 30/07/2026, en conditions reelles. Apres une panne de 90 s
        du consommateur, celui-ci rattrape son retard : les messages en attente
        affichent une latence de 80 a 120 secondes, ce qui est **exact** — ils
        ont reellement attendu. Mais ces valeurs restent dans la fenetre de
        5 000 echantillons pendant environ seize minutes a 5 tx/s, et le p95
        continue d'annoncer 80 secondes alors que le systeme traite en 57 ms.

        Le chiffre n'est pas faux, il repond simplement a une autre question.
        On publie donc les deux, nommes sans ambiguite :
          * `latence_p95_ms`        : sur les 5 000 dernieres transactions ;
          * `latence_p95_recente_ms`: sur les 60 dernieres secondes.

        Le premier montre qu'un incident a eu lieu, le second l'etat courant.
        """
        toutes = self._valeurs()
        recentes = self._valeurs(depuis_s=self.fenetre_recente_s)
        return {
            "transactions_traitees": self.traitees,
            "alertes_emises": self.alertes,
            "messages_illisibles": self.messages_illisibles,
            "duree_s": round(self.duree_s, 1),
            "debit_moyen_tx_s": round(self.debit_moyen_tx_s, 2),
            "debit_instantane_tx_s": round(self.debit_instantane_tx_s(), 2),
            "latence_mediane_ms": round(centile(toutes, 0.50) * 1000, 2),
            "latence_p95_ms": round(centile(toutes, 0.95) * 1000, 2),
            "latence_p99_ms": round(centile(toutes, 0.99) * 1000, 2),
            "latence_max_ms": round(max(toutes) * 1000, 2) if toutes else 0.0,
            "echantillon_latence": len(toutes),
            # Etat courant, insensible aux incidents passes.
            "latence_p95_recente_ms": round(centile(recentes, 0.95) * 1000, 2),
            "latence_mediane_recente_ms": round(centile(recentes, 0.50) * 1000, 2),
            "echantillon_recent": len(recentes),
            "fenetre_recente_s": self.fenetre_recente_s,
        }

    def resume_lisible(self, instantane: dict | None = None) -> str:
        """Ligne de journal courte.

        Passez la photographie deja prise plutot que d'en declencher une
        seconde : sans cela le debit instantane afficherait toujours zero, la
        premiere photographie ayant deja consomme la fenetre.
        """
        m = instantane if instantane is not None else self.instantane()
        return (f"{m['transactions_traitees']} tx | {m['debit_instantane_tx_s']} tx/s "
                f"| p95 {m['latence_p95_recente_ms']} ms sur {m['fenetre_recente_s']} s "
                f"(p95 fenetre longue {m['latence_p95_ms']} ms) "
                f"| {m['alertes_emises']} alerte(s)")
