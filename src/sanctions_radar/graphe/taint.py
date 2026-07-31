"""Propagation de la contamination dans le graphe des transactions.

LE PROBLEME, EN UNE IMAGE
--------------------------
Une adresse sanctionnee envoie 1 BTC. Le beneficiaire melange cette somme avec
9 BTC parfaitement propres, puis reverse le tout a quelqu'un d'autre. Ce
troisieme acteur a-t-il recu de l'argent sanctionne ?

Oui — mais pas 100 %. Il en a recu **un dixieme**. Toute la difficulte tient
dans ce chiffre, et trois doctrines s'opposent sur la maniere de le calculer.

| Regle | Principe | Ce qu'elle donne ici |
|---|---|---|
| **Poison** | une entree sale rend toutes les sorties sales | 100 % — absurde |
| **Haircut** | chaque sortie herite de la **proportion** sale en entree | **10 %** |
| **FIFO** | premier entre, premier sorti (doctrine *Clayton's case*) | 0 % ou 100 % selon l'ordre |

On applique le **haircut**, pour une raison verifiable : c'est la seule regle
qui **conserve la valeur sale**. La somme des valeurs contaminees en sortie
egale celle en entree, aux frais de minage pres. Le poison en fabrique
(1 BTC sale entre, 10 BTC sales sortent), FIFO exige un ordonnancement des
UTXO que la blockchain ne fournit pas.

LA FORMULE
----------
Pour une transaction dont les entrees valent v_i et portent une part sale p_i :

    part_sortante  =  ( Σ v_i × p_i )  /  ( Σ v_i )

Toutes les sorties heritent de la **meme** part, quelle que soit leur taille.
C'est la consequence directe du modele biparti : le pot est commun, personne ne
peut dire quelle entree a finance quelle sortie.

DEUX CHOIX QU'IL FAUT ASSUMER
------------------------------
1. **On garde le maximum sur les chemins**, pas la moyenne. Une adresse
   atteinte par deux chemins, l'un a 40 % et l'autre a 3 %, est retenue a 40 %.
   Motif metier : un analyste conformite veut le **lien le plus fort** avec
   l'entite sanctionnee, pas une moyenne qui le diluerait. Comme le haircut ne
   fait que decroitre le long d'un chemin, ce maximum est le chemin le moins
   dilue.
2. **Un seuil de coupure.** Sans lui, la contamination se propage a la
   blockchain entiere avec des parts infinitesimales. Une adresse a 0,0001 %
   n'est pas une piste, c'est du bruit — et la poursuivre coute des heures
   d'appels reseau pour rien.

Tout ce module est **pur** : pas de reseau, pas de base, pas d'horloge. C'est ce
qui permet de le tester sur des graphes ecrits a la main, et de defendre son
exactitude ligne par ligne.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from .modele import Graphe, Transaction

# En deca de cette part, on cesse de propager. 0,1 % d'un bitcoin represente
# environ 1 000 satoshis : sous ce seuil, le lien n'a plus de valeur d'enquete.
SEUIL_DEFAUT = 0.001

# Nombre maximal de transactions traitees par saut. Protege contre une adresse
# a tres fort degre (un service d'echange, un mixeur) qui ferait exploser le
# parcours. Les transactions sont triees par valeur contaminee decroissante :
# ce qu'on coupe est toujours ce qui porte le moins d'argent sale.
PLAFOND_TRANSACTIONS_DEFAUT = 5000


@dataclass(frozen=True)
class Contamination:
    """Ce qu'on sait d'une adresse touchee par la propagation."""

    adresse: str
    # Part sale la plus forte observee, entre 0 et 1.
    part: float
    # Valeur sale recue, en satoshis, cumulee sur les receptions observees.
    valeur_contaminee: int
    # Valeur totale recue par les chemins observes, en satoshis.
    valeur_recue: int
    # Distance minimale, en nombre de transactions, a une adresse sanctionnee.
    saut: int
    # Identifiants des transactions du chemin qui donne `part`.
    chemin: tuple[str, ...] = ()

    @property
    def part_pourcent(self) -> float:
        return round(self.part * 100, 4)

    def as_dict(self) -> dict:
        return {
            "adresse": self.adresse,
            "part": round(self.part, 8),
            "part_pourcent": self.part_pourcent,
            "valeur_contaminee_satoshi": self.valeur_contaminee,
            "valeur_recue_satoshi": self.valeur_recue,
            "saut": self.saut,
            "chemin": list(self.chemin),
        }


@dataclass(frozen=True)
class Propagation:
    """Resultat complet d'une propagation, avec de quoi juger sa completude."""

    contaminations: dict[str, Contamination]
    transactions_traitees: int
    transactions_ignorees_seuil: int
    transactions_ignorees_plafond: int
    # Adresses contaminees qu'on n'a pas pu explorer faute de sauts restants.
    # Les nommer evite de faire croire que le parcours est exhaustif.
    frontiere: tuple[str, ...]
    sauts_effectues: int

    def au_dessus_de(self, part_minimale: float) -> list[Contamination]:
        """Contaminations triees par valeur sale decroissante."""
        retenues = [c for c in self.contaminations.values()
                    if c.part >= part_minimale and c.saut > 0]
        return sorted(retenues,
                      key=lambda c: (c.valeur_contaminee, c.part), reverse=True)

    def resume(self) -> dict:
        # Les cles sont des chaines et non des entiers : BSON, le format de
        # stockage de MongoDB, refuse les cles numeriques. Un resume qu'on ne
        # peut pas enregistrer ne sert a rien.
        par_saut: dict[int, int] = {}
        for c in self.contaminations.values():
            par_saut[c.saut] = par_saut.get(c.saut, 0) + 1
        return {
            "adresses_contaminees": len(self.contaminations),
            "par_saut": {str(saut): nombre
                         for saut, nombre in sorted(par_saut.items())},
            "transactions_traitees": self.transactions_traitees,
            "ignorees_sous_le_seuil": self.transactions_ignorees_seuil,
            "ignorees_par_plafond": self.transactions_ignorees_plafond,
            "frontiere_non_exploree": len(self.frontiere),
            "sauts_effectues": self.sauts_effectues,
        }


def ratio_contamination(transaction: Transaction,
                        parts: Mapping[str, float]) -> float:
    """Part sale des sorties d'une transaction, par la regle du haircut.

    C'est LA formule du projet, et elle tient en trois lignes :

        part = ( Σ valeur_entree × part_entree ) / ( Σ valeur_entree )

    Une entree dont l'adresse est inconnue de `parts` est consideree propre —
    on n'invente pas de contamination faute d'information.

    Renvoie 0 pour une transaction sans entree de valeur (cas de la transaction
    de recompense de bloc, ou d'un graphe incomplet).
    """
    total = transaction.total_entree
    if total <= 0:
        return 0.0
    sale = sum(mouvement.valeur * parts.get(mouvement.adresse, 0.0)
               for mouvement in transaction.entrees)
    # Bornage : une somme de flottants peut deriver de quelques 1e-16.
    return max(0.0, min(1.0, sale / total))


def valeur_sale_conservee(transaction: Transaction,
                          parts: Mapping[str, float]) -> tuple[int, int]:
    """Valeur sale en entree et en sortie. Sert a verifier la conservation.

    Le haircut garantit que les deux sont egales aux frais de minage pres.
    C'est la propriete qui distingue cette regle du poison, et elle se teste.
    """
    ratio = ratio_contamination(transaction, parts)
    entree = sum(int(m.valeur * parts.get(m.adresse, 0.0))
                 for m in transaction.entrees)
    sortie = sum(int(m.valeur * ratio) for m in transaction.sorties)
    return entree, sortie


def _fusionner(existante: Contamination | None,
               candidate: Contamination) -> Contamination:
    """Combine deux contaminations d'une meme adresse.

    La part retenue est le **maximum** — le lien le plus fort. Les valeurs, en
    revanche, s'additionnent : deux receptions sales sont deux receptions.
    """
    if existante is None:
        return candidate
    if candidate.part > existante.part:
        # Le nouveau chemin est plus fort : il devient la reference.
        return replace(
            candidate,
            valeur_contaminee=existante.valeur_contaminee + candidate.valeur_contaminee,
            valeur_recue=existante.valeur_recue + candidate.valeur_recue,
            saut=min(existante.saut, candidate.saut),
        )
    return replace(
        existante,
        valeur_contaminee=existante.valeur_contaminee + candidate.valeur_contaminee,
        valeur_recue=existante.valeur_recue + candidate.valeur_recue,
        saut=min(existante.saut, candidate.saut),
    )


def propager(graphe: Graphe,
             semences: set[str],
             sauts: int,
             seuil: float = SEUIL_DEFAUT,
             plafond_transactions: int = PLAFOND_TRANSACTIONS_DEFAUT) -> Propagation:
    """Propage la contamination depuis les adresses sanctionnees, sur `sauts`.

    Un « saut » est une transaction traversee. Trois sauts signifient donc
    « l'argent a change de mains trois fois ».

    Le parcours avance saut par saut. A chaque niveau, les transactions sont
    traitees **par valeur contaminee decroissante** : si le plafond coupe,
    il coupe toujours ce qui porte le moins d'argent sale. Ce n'est pas une
    optimisation, c'est l'ordre dans lequel un analyste travaille.
    """
    if sauts < 0:
        raise ValueError("le nombre de sauts ne peut pas etre negatif")
    if not 0.0 <= seuil <= 1.0:
        raise ValueError("le seuil doit etre compris entre 0 et 1")

    contaminations: dict[str, Contamination] = {
        adresse: Contamination(adresse=adresse, part=1.0, valeur_contaminee=0,
                               valeur_recue=0, saut=0, chemin=())
        for adresse in semences
    }
    parts: dict[str, float] = {adresse: 1.0 for adresse in semences}
    chemins: dict[str, tuple[str, ...]] = {adresse: () for adresse in semences}

    frontiere: set[str] = set(semences)
    transactions_vues: set[str] = set()
    traitees = ignorees_seuil = ignorees_plafond = 0
    saut_effectue = 0

    for saut in range(1, sauts + 1):
        if not frontiere:
            break

        # Transactions alimentees par la frontiere courante, dedupliquees.
        candidates: dict[str, Transaction] = {}
        for adresse in frontiere:
            for transaction in graphe.depenses_de(adresse):
                if transaction.txid not in transactions_vues:
                    candidates[transaction.txid] = transaction
        if not candidates:
            break

        # Tri par valeur contaminee decroissante : ce qu'on coupe au plafond
        # est toujours ce qui porte le moins d'argent sale.
        ordonnees = sorted(
            candidates.values(),
            key=lambda t: ratio_contamination(t, parts) * t.total_entree,
            reverse=True,
        )
        if len(ordonnees) > plafond_transactions:
            ignorees_plafond += len(ordonnees) - plafond_transactions
            ordonnees = ordonnees[:plafond_transactions]

        prochaine: set[str] = set()
        for transaction in ordonnees:
            transactions_vues.add(transaction.txid)
            ratio = ratio_contamination(transaction, parts)
            if ratio < seuil:
                ignorees_seuil += 1
                continue
            traitees += 1

            # Le chemin le plus court parmi les entrees contaminees.
            chemin_amont = min(
                (chemins.get(m.adresse, ()) for m in transaction.entrees
                 if parts.get(m.adresse, 0.0) > 0),
                key=len, default=())
            chemin = chemin_amont + (transaction.txid,)

            for sortie in transaction.sorties:
                # Une adresse qui se rend la monnaie a elle-meme ne constitue
                # pas un saut : elle est deja au niveau precedent.
                candidate = Contamination(
                    adresse=sortie.adresse,
                    part=ratio,
                    valeur_contaminee=int(sortie.valeur * ratio),
                    valeur_recue=sortie.valeur,
                    saut=saut,
                    chemin=chemin,
                )
                avant = contaminations.get(sortie.adresse)
                apres = _fusionner(avant, candidate)
                contaminations[sortie.adresse] = apres
                if apres.part > parts.get(sortie.adresse, 0.0):
                    parts[sortie.adresse] = apres.part
                    chemins[sortie.adresse] = apres.chemin
                prochaine.add(sortie.adresse)

        saut_effectue = saut
        # On ne repart que des adresses reellement contaminees au-dessus du
        # seuil : les autres n'ont rien a transmettre.
        frontiere = {a for a in prochaine if parts.get(a, 0.0) >= seuil}

    # Ce qui reste dans la frontiere n'a pas ete explore : le dire evite de
    # faire croire que le resultat est exhaustif.
    return Propagation(
        contaminations=contaminations,
        transactions_traitees=traitees,
        transactions_ignorees_seuil=ignorees_seuil,
        transactions_ignorees_plafond=ignorees_plafond,
        frontiere=tuple(sorted(frontiere)),
        sauts_effectues=saut_effectue,
    )
