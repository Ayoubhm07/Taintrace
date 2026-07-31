"""Tests de la propagation de contamination — le coeur intellectuel du projet.

Le cahier des charges exige explicitement que cette partie soit testee. Les
graphes utilises ici sont ecrits a la main, avec des montants ronds, pour que
chaque resultat attendu soit **calculable de tete** — c'est ce qui rend un test
defendable a l'oral.
"""

from __future__ import annotations

import pytest

from sanctions_radar.graphe.modele import Graphe, Mouvement, Transaction
from sanctions_radar.graphe.taint import (
    Contamination, propager, ratio_contamination, valeur_sale_conservee,
)

BTC = 100_000_000        # un bitcoin, en satoshis

SALE = "1Sanctionnee"    # adresse sanctionnee (graine)
PROPRE = "1Propre"
BOB = "1Bob"
CAROLE = "1Carole"
DIANE = "1Diane"


def tx(txid, entrees, sorties, horodatage=None):
    return Transaction(
        txid=txid,
        entrees=tuple(Mouvement(a, v) for a, v in entrees),
        sorties=tuple(Mouvement(a, v) for a, v in sorties),
        horodatage=horodatage,
    )


def graphe(*transactions):
    g = Graphe()
    for t in transactions:
        g.ajouter(t)
    return g


# ==========================================================================
# La formule elle-meme
# ==========================================================================

class TestRatioContamination:
    def test_une_entree_entierement_sale(self):
        t = tx("a", [(SALE, 1 * BTC)], [(BOB, 1 * BTC)])
        assert ratio_contamination(t, {SALE: 1.0}) == 1.0

    def test_une_entree_entierement_propre(self):
        t = tx("a", [(PROPRE, 1 * BTC)], [(BOB, 1 * BTC)])
        assert ratio_contamination(t, {SALE: 1.0}) == 0.0

    def test_l_exemple_du_module_un_sale_neuf_propres(self):
        """1 BTC sale melange a 9 BTC propres : les sorties sont a 10 %.
        C'est l'exemple qui ouvre le module, il doit tomber juste."""
        t = tx("a", [(SALE, 1 * BTC), (PROPRE, 9 * BTC)], [(BOB, 10 * BTC)])
        assert ratio_contamination(t, {SALE: 1.0}) == pytest.approx(0.10)

    def test_la_part_de_l_entree_est_prise_en_compte(self):
        """Une entree deja diluee a 50 % ne contamine qu'a hauteur de 50 %."""
        t = tx("a", [(BOB, 2 * BTC), (PROPRE, 2 * BTC)], [(CAROLE, 4 * BTC)])
        assert ratio_contamination(t, {BOB: 0.5}) == pytest.approx(0.25)

    def test_plusieurs_entrees_sales_de_parts_differentes(self):
        # (1 x 1,0 + 3 x 0,2) / 4 = 1,6 / 4 = 0,4
        t = tx("a", [(SALE, 1 * BTC), (BOB, 3 * BTC)], [(CAROLE, 4 * BTC)])
        assert ratio_contamination(t, {SALE: 1.0, BOB: 0.2}) == pytest.approx(0.40)

    def test_une_adresse_inconnue_est_consideree_propre(self):
        """On n'invente pas de contamination faute d'information."""
        t = tx("a", [("1Inconnue", 1 * BTC)], [(BOB, 1 * BTC)])
        assert ratio_contamination(t, {}) == 0.0

    def test_transaction_sans_entree_de_valeur(self):
        """Cas de la recompense de bloc, ou d'un graphe incomplet."""
        assert ratio_contamination(tx("a", [], [(BOB, 1 * BTC)]), {SALE: 1.0}) == 0.0

    def test_le_ratio_reste_borne_entre_zero_et_un(self):
        t = tx("a", [(SALE, 1 * BTC)], [(BOB, 1 * BTC)])
        assert 0.0 <= ratio_contamination(t, {SALE: 1.0}) <= 1.0


# ==========================================================================
# La propriete qui justifie le choix du haircut
# ==========================================================================

class TestConservationDeLaValeur:
    def test_la_valeur_sale_est_conservee_aux_frais_pres(self):
        """C'est LA raison de choisir le haircut plutot que le poison :
        1 BTC sale entre, 1 BTC sale sort. Le poison en fabriquerait 10."""
        t = tx("a", [(SALE, 1 * BTC), (PROPRE, 9 * BTC)],
               [(BOB, 6 * BTC), (CAROLE, 4 * BTC)])
        entree, sortie = valeur_sale_conservee(t, {SALE: 1.0})
        assert entree == 1 * BTC
        assert sortie == pytest.approx(1 * BTC, rel=1e-6)

    def test_la_conservation_tient_avec_des_frais(self):
        # 10 BTC entrent, 9,99 sortent : 0,01 part en frais de minage.
        t = tx("a", [(SALE, 1 * BTC), (PROPRE, 9 * BTC)],
               [(BOB, 9_990_000_00)])
        entree, sortie = valeur_sale_conservee(t, {SALE: 1.0})
        assert sortie <= entree            # jamais de creation de valeur sale
        assert sortie == pytest.approx(entree, rel=0.002)

    def test_le_poison_ne_conserverait_pas(self):
        """Contre-epreuve explicite. Avec la regle du poison, 1 BTC sale
        produirait 10 BTC sales : la valeur serait fabriquee."""
        t = tx("a", [(SALE, 1 * BTC), (PROPRE, 9 * BTC)], [(BOB, 10 * BTC)])
        poison = t.total_sortie          # ce que donnerait la regle du poison
        _, haircut = valeur_sale_conservee(t, {SALE: 1.0})
        assert poison == 10 * BTC
        assert haircut == pytest.approx(1 * BTC, rel=1e-6)


# ==========================================================================
# La propagation, saut par saut
# ==========================================================================

class TestPropagation:
    def test_un_saut(self):
        g = graphe(tx("t1", [(SALE, 1 * BTC)], [(BOB, 1 * BTC)]))
        r = propager(g, {SALE}, sauts=1)
        assert r.contaminations[BOB].part == 1.0
        assert r.contaminations[BOB].saut == 1
        assert r.contaminations[BOB].valeur_contaminee == 1 * BTC

    def test_la_chaine_sur_trois_sauts_avec_dilution(self):
        """Le scenario complet du projet : l'argent se dilue de main en main.

            SALE --1 BTC--> BOB
            BOB (1) + PROPRE (1) --> CAROLE (2)      -> 50 %
            CAROLE (2) + PROPRE (2) --> DIANE (4)    -> 25 %

        Diane n'a jamais entendu parler de l'entite sanctionnee, et pourtant
        un quart de ce qu'elle a recu en vient. C'est exactement le probleme
        que le projet resout.
        """
        g = graphe(
            tx("t1", [(SALE, 1 * BTC)], [(BOB, 1 * BTC)]),
            tx("t2", [(BOB, 1 * BTC), (PROPRE, 1 * BTC)], [(CAROLE, 2 * BTC)]),
            tx("t3", [(CAROLE, 2 * BTC), ("1Autre", 2 * BTC)], [(DIANE, 4 * BTC)]),
        )
        r = propager(g, {SALE}, sauts=3)

        assert r.contaminations[BOB].part == pytest.approx(1.00)
        assert r.contaminations[CAROLE].part == pytest.approx(0.50)
        assert r.contaminations[DIANE].part == pytest.approx(0.25)
        assert r.contaminations[DIANE].saut == 3
        assert r.contaminations[DIANE].chemin == ("t1", "t2", "t3")
        assert r.contaminations[DIANE].valeur_contaminee == 1 * BTC

    def test_le_nombre_de_sauts_est_respecte(self):
        g = graphe(
            tx("t1", [(SALE, 1 * BTC)], [(BOB, 1 * BTC)]),
            tx("t2", [(BOB, 1 * BTC)], [(CAROLE, 1 * BTC)]),
            tx("t3", [(CAROLE, 1 * BTC)], [(DIANE, 1 * BTC)]),
        )
        deux = propager(g, {SALE}, sauts=2)
        assert BOB in deux.contaminations and CAROLE in deux.contaminations
        assert DIANE not in deux.contaminations
        # Et Carole est nommee dans la frontiere : on ne pretend pas avoir fini.
        assert CAROLE in deux.frontiere

    def test_zero_saut_ne_contamine_que_les_graines(self):
        g = graphe(tx("t1", [(SALE, 1 * BTC)], [(BOB, 1 * BTC)]))
        r = propager(g, {SALE}, sauts=0)
        assert set(r.contaminations) == {SALE}

    def test_le_maximum_l_emporte_entre_deux_chemins(self):
        """Diane recoit par deux chemins : 100 % et 10 %. On retient 100 %,
        parce qu'un analyste veut le lien le plus fort, pas une moyenne."""
        g = graphe(
            tx("t1", [(SALE, 1 * BTC)], [(BOB, 1 * BTC), (CAROLE, 0)]),
            tx("fort", [(BOB, 1 * BTC)], [(DIANE, 1 * BTC)]),
            tx("faible", [(SALE, 1 * BTC), (PROPRE, 9 * BTC)], [(DIANE, 10 * BTC)]),
        )
        r = propager(g, {SALE}, sauts=2)
        assert r.contaminations[DIANE].part == pytest.approx(1.0)

    def test_les_valeurs_s_additionnent_sur_plusieurs_receptions(self):
        g = graphe(
            tx("t1", [(SALE, 1 * BTC)], [(BOB, 1 * BTC)]),
            tx("t2", [(SALE, 2 * BTC)], [(BOB, 2 * BTC)]),
        )
        r = propager(g, {SALE}, sauts=1)
        assert r.contaminations[BOB].valeur_contaminee == 3 * BTC
        assert r.contaminations[BOB].valeur_recue == 3 * BTC

    def test_un_cycle_ne_boucle_pas_indefiniment(self):
        """L'argent qui revient a son point de depart ne doit pas faire tourner
        l'algorithme sans fin."""
        g = graphe(
            tx("t1", [(SALE, 1 * BTC)], [(BOB, 1 * BTC)]),
            tx("t2", [(BOB, 1 * BTC)], [(SALE, 1 * BTC)]),
        )
        r = propager(g, {SALE}, sauts=10)     # ne doit pas boucler
        assert r.contaminations[SALE].part == 1.0

    def test_plusieurs_graines(self):
        g = graphe(
            tx("t1", [("1Sale1", 1 * BTC)], [(BOB, 1 * BTC)]),
            tx("t2", [("1Sale2", 1 * BTC)], [(CAROLE, 1 * BTC)]),
        )
        r = propager(g, {"1Sale1", "1Sale2"}, sauts=1)
        assert r.contaminations[BOB].part == 1.0
        assert r.contaminations[CAROLE].part == 1.0

    def test_graphe_vide(self):
        r = propager(Graphe(), {SALE}, sauts=3)
        assert set(r.contaminations) == {SALE}
        assert r.transactions_traitees == 0


# ==========================================================================
# Le seuil et le plafond
# ==========================================================================

class TestSeuilEtPlafond:
    def test_sous_le_seuil_la_propagation_s_arrete(self):
        """1 BTC sale dilue dans 10 000 : 0,01 %. Sous le seuil de 0,1 %,
        ce n'est plus une piste mais du bruit."""
        g = graphe(
            tx("t1", [(SALE, 1 * BTC), (PROPRE, 9_999 * BTC)], [(BOB, 10_000 * BTC)]),
            tx("t2", [(BOB, 10_000 * BTC)], [(CAROLE, 10_000 * BTC)]),
        )
        r = propager(g, {SALE}, sauts=2, seuil=0.001)
        assert BOB not in r.contaminations
        assert CAROLE not in r.contaminations
        assert r.transactions_ignorees_seuil >= 1

    def test_un_seuil_a_zero_propage_tout(self):
        g = graphe(
            tx("t1", [(SALE, 1 * BTC), (PROPRE, 9_999 * BTC)], [(BOB, 10_000 * BTC)]))
        r = propager(g, {SALE}, sauts=1, seuil=0.0)
        assert r.contaminations[BOB].part == pytest.approx(0.0001)

    def test_le_plafond_coupe_ce_qui_porte_le_moins_d_argent_sale(self):
        """Le tri par valeur contaminee n'est pas une optimisation : il garantit
        que ce qu'on abandonne est toujours le moins interessant."""
        g = graphe(
            tx("grosse", [(SALE, 100 * BTC)], [(BOB, 100 * BTC)]),
            tx("moyenne", [(SALE, 10 * BTC)], [(CAROLE, 10 * BTC)]),
            tx("petite", [(SALE, 1 * BTC)], [(DIANE, 1 * BTC)]),
        )
        r = propager(g, {SALE}, sauts=1, plafond_transactions=2)
        assert BOB in r.contaminations        # la plus grosse est gardee
        assert CAROLE in r.contaminations
        assert DIANE not in r.contaminations  # la plus petite est coupee
        assert r.transactions_ignorees_plafond == 1

    def test_parametres_invalides(self):
        with pytest.raises(ValueError):
            propager(Graphe(), {SALE}, sauts=-1)
        with pytest.raises(ValueError):
            propager(Graphe(), {SALE}, sauts=1, seuil=1.5)


# ==========================================================================
# Ce que le resultat expose
# ==========================================================================

class TestResultat:
    def test_le_resume_compte_par_saut(self):
        g = graphe(
            tx("t1", [(SALE, 1 * BTC)], [(BOB, 1 * BTC)]),
            tx("t2", [(BOB, 1 * BTC)], [(CAROLE, 1 * BTC)]),
        )
        resume = propager(g, {SALE}, sauts=2).resume()
        # Cles en chaines : BSON refuse les cles entieres, et ce resume part
        # en base. Regression rencontree le 30/07/2026 sur la premiere
        # construction reelle du graphe.
        assert resume["par_saut"] == {"0": 1, "1": 1, "2": 1}
        assert resume["sauts_effectues"] == 2

    def test_le_resume_est_enregistrable_en_base(self):
        """Non-regression : `insert_one` refusait le document faute de cles
        textuelles, apres vingt minutes d'exploration reussie."""
        import bson

        g = graphe(tx("t1", [(SALE, 1 * BTC)], [(BOB, 1 * BTC)]))
        bson.encode(propager(g, {SALE}, sauts=1).resume())

    def test_au_dessus_de_exclut_les_graines_et_trie(self):
        g = graphe(
            tx("t1", [(SALE, 1 * BTC)], [(BOB, 1 * BTC)]),
            tx("t2", [(SALE, 5 * BTC)], [(CAROLE, 5 * BTC)]),
        )
        classement = propager(g, {SALE}, sauts=1).au_dessus_de(0.5)
        assert [c.adresse for c in classement] == [CAROLE, BOB]
        assert SALE not in [c.adresse for c in classement]

    def test_la_contamination_est_serialisable(self):
        import json
        c = Contamination(BOB, 0.25, 1000, 4000, 2, ("t1", "t2"))
        json.dumps(c.as_dict())
        assert c.part_pourcent == 25.0
