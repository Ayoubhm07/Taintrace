"""Le graphe des transactions Bitcoin, reduit a ce que la contamination exige.

POURQUOI UN GRAPHE BIPARTI, ET NON ADRESSE -> ADRESSE
------------------------------------------------------
La tentation est de relier directement l'expediteur au beneficiaire :

    (Alice) --2 BTC--> (Bob)

C'est faux. Une transaction Bitcoin prend *n* entrees et produit *m* sorties,
et **rien dans le protocole ne dit quelle entree a finance quelle sortie**. Les
fonds sont melanges dans un pot commun puis redistribues.

    Alice   1,0 BTC ─┐                ┌─> Bob      1,4 BTC
                     ├─> [ tx abc ] ──┤
    Carole  1,0 BTC ─┘                └─> Diane    0,6 BTC

Dire « Alice a paye Bob » serait inventer une attribution qui n'existe pas. On
garde donc la transaction comme noeud a part entiere :

    (:Adresse)-[:ALIMENTE]->(:Transaction)-[:CREDITE]->(:Adresse)

C'est ce mensonge par simplification que la modelisation biparti evite — et
c'est aussi ce qui rend la regle du *haircut* naturelle : on raisonne sur le pot
commun, pas sur des paires.

CE QUE CE MODULE NE FAIT PAS
-----------------------------
Aucune entree/sortie, aucun appel reseau, aucune base. Ce sont des structures
de donnees et rien d'autre, ce qui permet de tester l'algorithme de
contamination sur des graphes ecrits a la main.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Mouvement:
    """Une adresse et le montant qu'elle engage, en satoshis.

    Un satoshi vaut un cent-millionieme de bitcoin. On travaille en entiers :
    representer des montants monetaires en nombres a virgule flottante est une
    faute classique qui finit par perdre des satoshis dans les arrondis.
    """

    adresse: str
    valeur: int


@dataclass(frozen=True)
class Transaction:
    """Une transaction : ce qui entre dans le pot, ce qui en sort."""

    txid: str
    entrees: tuple[Mouvement, ...]
    sorties: tuple[Mouvement, ...]
    horodatage: int | None = None

    @property
    def total_entree(self) -> int:
        return sum(m.valeur for m in self.entrees)

    @property
    def total_sortie(self) -> int:
        return sum(m.valeur for m in self.sorties)

    @property
    def frais(self) -> int:
        """Ce que les mineurs prelevent : la difference entre entrees et sorties.

        Toujours positif sur une transaction valide. Une valeur negative
        signalerait un graphe incomplet — typiquement des entrees dont on n'a
        pas su resoudre le montant.
        """
        return self.total_entree - self.total_sortie


@dataclass
class Graphe:
    """Un ensemble de transactions, indexe pour la propagation.

    L'index `depenses_par_adresse` repond a la seule question que pose la
    contamination : « quelles transactions cette adresse a-t-elle alimentees ? »
    C'est la direction aval — celle que suit l'argent.
    """

    transactions: dict[str, Transaction] = field(default_factory=dict)
    depenses_par_adresse: dict[str, set[str]] = field(
        default_factory=lambda: defaultdict(set))
    recus_par_adresse: dict[str, set[str]] = field(
        default_factory=lambda: defaultdict(set))

    def ajouter(self, transaction: Transaction) -> bool:
        """Ajoute une transaction. Renvoie False si elle etait deja connue.

        L'idempotence compte : l'exploration atteint souvent la meme
        transaction par deux chemins differents.
        """
        if transaction.txid in self.transactions:
            return False
        self.transactions[transaction.txid] = transaction
        for mouvement in transaction.entrees:
            self.depenses_par_adresse[mouvement.adresse].add(transaction.txid)
        for mouvement in transaction.sorties:
            self.recus_par_adresse[mouvement.adresse].add(transaction.txid)
        return True

    def depenses_de(self, adresse: str) -> tuple[Transaction, ...]:
        """Transactions ou cette adresse figure en entree, donc depense."""
        return tuple(self.transactions[txid]
                     for txid in sorted(self.depenses_par_adresse.get(adresse, ())))

    @property
    def adresses(self) -> set[str]:
        return set(self.depenses_par_adresse) | set(self.recus_par_adresse)

    def __len__(self) -> int:
        return len(self.transactions)

    def resume(self) -> dict:
        return {
            "transactions": len(self.transactions),
            "adresses": len(self.adresses),
            "aretes": sum(len(t.entrees) + len(t.sorties)
                          for t in self.transactions.values()),
        }
