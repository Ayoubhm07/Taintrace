"""Tests du regroupement par co-depense.

L'enjeu de ces tests : le regroupement est **agressif**. Il declare que deux
adresses appartiennent au meme proprietaire, et cette conclusion se propage
ensuite a tout le calcul de contamination. Une erreur ici contamine des
innocents — c'est le pire defaut possible pour un outil de conformite.

D'ou l'attention particuliere portee au CoinJoin, le cas ou l'heuristique
donne une reponse fausse.
"""

from __future__ import annotations

from sanctions_radar.graphe.cluster import (
    construire_clusters, est_coinjoin, etendre_semences,
)
from sanctions_radar.graphe.modele import Graphe, Mouvement, Transaction

BTC = 100_000_000
SALE = "1Sanctionnee"


def tx(txid, entrees, sorties):
    return Transaction(
        txid=txid,
        entrees=tuple(Mouvement(a, v) for a, v in entrees),
        sorties=tuple(Mouvement(a, v) for a, v in sorties),
    )


def graphe(*transactions):
    g = Graphe()
    for t in transactions:
        g.ajouter(t)
    return g


class TestCoDepense:
    def test_deux_entrees_signifient_meme_proprietaire(self):
        """Le fondement : il a fallu les deux cles privees pour signer."""
        g = graphe(tx("t1", [("1A", 1 * BTC), ("1B", 1 * BTC)], [("1C", 2 * BTC)]))
        clusters = construire_clusters(g)
        assert clusters.meme_entite("1A", "1B")

    def test_une_seule_entree_ne_regroupe_rien(self):
        g = graphe(tx("t1", [("1A", 1 * BTC)], [("1B", 1 * BTC)]))
        assert construire_clusters(g).membres("1A") == {"1A"}

    def test_le_regroupement_est_transitif(self):
        """A signe avec B, B signe avec C : les trois sont au meme proprietaire."""
        g = graphe(
            tx("t1", [("1A", 1 * BTC), ("1B", 1 * BTC)], [("1X", 2 * BTC)]),
            tx("t2", [("1B", 1 * BTC), ("1C", 1 * BTC)], [("1Y", 2 * BTC)]),
        )
        clusters = construire_clusters(g)
        assert clusters.meme_entite("1A", "1C")
        assert clusters.membres("1A") == {"1A", "1B", "1C"}

    def test_les_beneficiaires_ne_sont_pas_regroupes(self):
        """Recevoir ensemble ne prouve rien : n'importe qui peut payer deux
        inconnus dans la meme transaction."""
        g = graphe(tx("t1", [("1A", 2 * BTC)], [("1B", 1 * BTC), ("1C", 1 * BTC)]))
        assert not construire_clusters(g).meme_entite("1B", "1C")

    def test_deux_groupes_restent_separes(self):
        g = graphe(
            tx("t1", [("1A", 1 * BTC), ("1B", 1 * BTC)], [("1X", 2 * BTC)]),
            tx("t2", [("1C", 1 * BTC), ("1D", 1 * BTC)], [("1Y", 2 * BTC)]),
        )
        clusters = construire_clusters(g)
        assert not clusters.meme_entite("1A", "1C")
        assert clusters.resume()["groupes_de_plus_d_une_adresse"] == 2

    def test_graphe_vide(self):
        assert construire_clusters(Graphe()).resume()["adresses_regroupees"] == 0


class TestCoinJoin:
    """LE cas ou l'heuristique se trompe, et ou la tromper coute cher."""

    def test_reconnait_un_coinjoin(self):
        """Trois inconnus melangent volontairement. Leurs sorties sont
        exactement egales : c'est la marque du procede."""
        melange = tx("cj",
                     [("1X", 1 * BTC), ("1Y", 1 * BTC), ("1Z", 1 * BTC)],
                     [("1P", 1 * BTC), ("1Q", 1 * BTC), ("1R", 1 * BTC)])
        assert est_coinjoin(melange) is True

    def test_un_coinjoin_ne_regroupe_personne(self):
        """LE test qui compte : sans cette exclusion, on declarerait que trois
        inconnus appartiennent a la meme entite, et on les contaminerait tous."""
        melange = tx("cj",
                     [("1X", 1 * BTC), ("1Y", 1 * BTC), ("1Z", 1 * BTC)],
                     [("1P", 1 * BTC), ("1Q", 1 * BTC), ("1R", 1 * BTC)])
        clusters = construire_clusters(graphe(melange))
        assert not clusters.meme_entite("1X", "1Y")
        assert clusters.resume()["coinjoins_ignores"] == 1

    def test_une_transaction_ordinaire_a_trois_entrees_reste_regroupee(self):
        """Contre-epreuve : trois entrees ne suffisent pas a crier au CoinJoin,
        il faut aussi des sorties egales."""
        ordinaire = tx("t1",
                       [("1A", 1 * BTC), ("1B", 2 * BTC), ("1C", 3 * BTC)],
                       [("1D", 5 * BTC), ("1E", 990_000_00)])
        assert est_coinjoin(ordinaire) is False
        assert construire_clusters(graphe(ordinaire)).meme_entite("1A", "1C")

    def test_deux_sorties_egales_ne_suffisent_pas(self):
        """Un paiement et son rendu de monnaie peuvent tomber juste. Le seuil
        est a trois pour ne pas exclure des transactions ordinaires."""
        t = tx("t1", [("1A", 1 * BTC), ("1B", 1 * BTC)],
               [("1C", 1 * BTC), ("1D", 1 * BTC)])
        assert est_coinjoin(t) is False

    def test_beaucoup_de_sorties_egales_mais_une_seule_entree(self):
        """Un seul payeur qui verse le meme montant a dix personnes n'est pas
        un CoinJoin : il n'y a qu'un participant."""
        t = tx("t1", [("1A", 10 * BTC)],
               [(f"1B{i}", 1 * BTC) for i in range(10)])
        assert est_coinjoin(t) is False

    def test_les_sorties_a_zero_sont_ignorees(self):
        """Les sorties OP_RETURN valent zero : trois d'entre elles ne font pas
        un CoinJoin."""
        t = Transaction(
            txid="t1",
            entrees=tuple(Mouvement(a, BTC) for a in ("1A", "1B", "1C")),
            sorties=tuple(Mouvement(f"1D{i}", 0) for i in range(3)),
        )
        assert est_coinjoin(t) is False


class TestEtendreSemences:
    def test_une_adresse_co_depensant_devient_une_graine(self):
        """Le scenario mesure sur les donnees reelles : une adresse a 0 % de
        contamination, mais dont l'entite sanctionnee detient la cle."""
        g = graphe(tx("t1", [(SALE, 1 * BTC), ("1Cachee", 1 * BTC)],
                      [("1Tiers", 2 * BTC)]))
        etendues, _, origine = etendre_semences(g, {SALE})
        assert "1Cachee" in etendues
        assert origine["1Cachee"] == SALE

    def test_le_beneficiaire_ne_devient_pas_une_graine(self):
        g = graphe(tx("t1", [(SALE, 1 * BTC)], [("1Tiers", 1 * BTC)]))
        etendues, _, _ = etendre_semences(g, {SALE})
        assert etendues == {SALE}

    def test_l_extension_est_transitive(self):
        g = graphe(
            tx("t1", [(SALE, 1 * BTC), ("1B", 1 * BTC)], [("1X", 2 * BTC)]),
            tx("t2", [("1B", 1 * BTC), ("1C", 1 * BTC)], [("1Y", 2 * BTC)]),
        )
        etendues, _, _ = etendre_semences(g, {SALE})
        assert etendues == {SALE, "1B", "1C"}

    def test_un_coinjoin_ne_propage_pas_la_sanction(self):
        """Une adresse sanctionnee qui participe a un CoinJoin ne doit PAS
        contaminer les autres participants : ce sont des inconnus."""
        melange = tx("cj",
                     [(SALE, 1 * BTC), ("1Inconnu1", 1 * BTC), ("1Inconnu2", 1 * BTC)],
                     [("1P", 1 * BTC), ("1Q", 1 * BTC), ("1R", 1 * BTC)])
        etendues, _, _ = etendre_semences(graphe(melange), {SALE})
        assert etendues == {SALE}

    def test_l_origine_permet_de_justifier_la_decision(self):
        """Un analyste doit pouvoir repondre a « pourquoi celle-la ? »."""
        g = graphe(tx("t1", [(SALE, 1 * BTC), ("1Cachee", 1 * BTC)],
                      [("1X", 2 * BTC)]))
        _, _, origine = etendre_semences(g, {SALE})
        assert origine == {"1Cachee": SALE}

    def test_sans_graine_rien_ne_s_etend(self):
        g = graphe(tx("t1", [("1A", 1 * BTC), ("1B", 1 * BTC)], [("1X", 2 * BTC)]))
        etendues, _, _ = etendre_semences(g, set())
        assert etendues == set()


class TestPerformance:
    def test_le_regroupement_ne_compare_pas_toutes_les_paires(self):
        """Sur les donnees reelles, 349 transactions multi-entrees engendrent
        plus d'un million de paires. Une union-find les traite en une passe."""
        import time
        transactions = [
            tx(f"t{i}", [(f"1A{i}", BTC), (f"1B{i}", BTC), (f"1C{i}", BTC)],
               [(f"1D{i}", 3 * BTC)])
            for i in range(2000)
        ]
        g = graphe(*transactions)
        debut = time.perf_counter()
        clusters = construire_clusters(g)
        duree = time.perf_counter() - debut
        assert clusters.resume()["groupes_de_plus_d_une_adresse"] == 2000
        assert duree < 2.0, f"regroupement trop lent : {duree:.2f}s"
