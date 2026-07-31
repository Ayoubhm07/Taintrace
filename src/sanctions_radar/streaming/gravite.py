"""Calcul de la gravite d'une alerte — fonctions pures.

POURQUOI LA GRAVITE N'EST PAS UN DETAIL
----------------------------------------
Sans gravite, une transaction de 600 satoshis (0,000006 bitcoin) et une de
913 bitcoins arrivent avec le meme poids dans la file d'un analyste. Celui-ci
traite dans l'ordre d'arrivee, se noie, et finit par ignorer l'outil.

En conformite, c'est le mode d'echec le plus courant : ce ne sont pas les
alertes manquees qui tuent un dispositif, ce sont les alertes trop nombreuses.

LES QUATRE NIVEAUX
------------------
| Niveau | Condition | Ce que fait l'analyste |
|--------|-----------|------------------------|
| CRITIQUE | une adresse **de la liste officielle** est impliquee | blocage immediat, obligation legale |
| HAUTE    | valeur exposee >= 1 BTC | traitement dans la journee |
| MOYENNE  | valeur exposee >= 0,01 BTC | traitement dans la semaine |
| BASSE    | en dessous | revue par lots |

Le critere est la **valeur exposee** — la somme portee par les seules adresses
surveillees — et non le montant total de la transaction. Une transaction de
10 bitcoins dont 0,001 touche une adresse gelee n'engage pas 10 bitcoins.

Les seuils sont des **choix**, pas des verites reglementaires. Aucune autorite
n'en publie. Ils sont donc parametrables et leur valeur figure dans chaque
alerte, pour que personne ne les prenne pour autre chose.
"""

from __future__ import annotations

CRITIQUE = "critique"
HAUTE = "haute"
MOYENNE = "moyenne"
BASSE = "basse"

# Ordre de tri : du plus urgent au moins urgent.
ORDRE = {CRITIQUE: 0, HAUTE: 1, MOYENNE: 2, BASSE: 3}

UN_BITCOIN = 100_000_000  # satoshis

SEUIL_HAUTE_SATOSHI = 1 * UN_BITCOIN
SEUIL_MOYENNE_SATOSHI = UN_BITCOIN // 100   # 0,01 BTC


def evaluer(valeur_exposee_satoshi: int,
            touche_liste_officielle: bool,
            seuil_haute: int = SEUIL_HAUTE_SATOSHI,
            seuil_moyenne: int = SEUIL_MOYENNE_SATOSHI) -> str:
    """Niveau de gravite d'une alerte. Fonction pure.

    `touche_liste_officielle` l'emporte sur tout : une adresse publiee par une
    autorite engage une obligation legale, quel que soit le montant. Traiter
    600 satoshis vers une adresse sanctionnee comme une alerte mineure serait
    une faute de conformite, pas une optimisation.
    """
    if touche_liste_officielle:
        return CRITIQUE
    if valeur_exposee_satoshi >= seuil_haute:
        return HAUTE
    if valeur_exposee_satoshi >= seuil_moyenne:
        return MOYENNE
    return BASSE


def plus_grave(gauche: str, droite: str) -> str:
    """Renvoie le plus urgent des deux niveaux.

    Sert a l'agregation : un dossier prend la gravite de son alerte la plus
    grave, jamais une moyenne. Une affaire contenant un fait critique reste
    critique, meme noyee dans vingt faits mineurs.
    """
    return gauche if ORDRE.get(gauche, 99) <= ORDRE.get(droite, 99) else droite


def rang(niveau: str) -> int:
    """Position de tri. Plus petit = plus urgent."""
    return ORDRE.get(niveau, 99)
