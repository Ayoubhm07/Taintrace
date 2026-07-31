"""Tests de l'exploration : traduction, cache, ordre de parcours.

Aucun appel reseau : le recuperateur et le cache sont remplaces par des doubles.
Ce qu'on verifie ici est ce qui ne peut pas se voir dans les journaux — que le
parcours suit bien l'argent, et non l'ordre alphabetique.
"""

from __future__ import annotations

from sanctions_radar.graphe.explorateur import (
    RapportExploration, explorer, transaction_depuis_flux,
)
from sanctions_radar.graphe.modele import Graphe

BTC = 100_000_000
SALE = "1Sanctionnee"


def flux(txid, entrees, sorties, horodatage=1626000000):
    """Fabrique une transaction au format interne (celui de `historique.py`)."""
    return {
        "hash": txid,
        "time": horodatage,
        "inputs": [{"prev_out": {"addr": a, "value": v}} for a, v in entrees],
        "out": [{"addr": a, "value": v} for a, v in sorties],
    }


class TestTraduction:
    def test_lit_une_transaction_du_format_interne(self):
        t = transaction_depuis_flux(flux("t1", [(SALE, 1 * BTC)], [("1Bob", 1 * BTC)]))
        assert t.txid == "t1"
        assert t.entrees[0].adresse == SALE
        assert t.entrees[0].valeur == 1 * BTC
        assert t.total_sortie == 1 * BTC
        assert t.horodatage == 1626000000

    def test_ecarte_les_sorties_sans_adresse(self):
        """Une sortie OP_RETURN ne recoit rien : elle n'a pas sa place dans un
        graphe de flux de valeur."""
        brute = flux("t1", [(SALE, 1 * BTC)], [("1Bob", 1 * BTC)])
        brute["out"].append({"addr": None, "value": 0})
        assert len(transaction_depuis_flux(brute).sorties) == 1

    def test_ecarte_les_entrees_sans_adresse_resolue(self):
        brute = flux("t1", [(SALE, 1 * BTC)], [("1Bob", 1 * BTC)])
        brute["inputs"].append({"prev_out": {"addr": None, "value": 0}})
        assert len(transaction_depuis_flux(brute).entrees) == 1

    def test_les_frais_se_deduisent(self):
        t = transaction_depuis_flux(
            flux("t1", [(SALE, 1 * BTC)], [("1Bob", 99_900_000)]))
        assert t.frais == 100_000

    def test_une_transaction_inexploitable_renvoie_none(self):
        for mauvaise in (None, {}, {"inputs": []}, {"hash": "t1"}, "texte", 42):
            assert transaction_depuis_flux(mauvaise) is None


class TestGraphe:
    def test_l_ajout_est_idempotent(self):
        """L'exploration atteint souvent la meme transaction par deux chemins."""
        g = Graphe()
        t = transaction_depuis_flux(flux("t1", [(SALE, 1 * BTC)], [("1Bob", 1 * BTC)]))
        assert g.ajouter(t) is True
        assert g.ajouter(t) is False
        assert len(g) == 1

    def test_l_index_des_depenses_repond_a_la_bonne_question(self):
        g = Graphe()
        g.ajouter(transaction_depuis_flux(
            flux("t1", [(SALE, 1 * BTC)], [("1Bob", 1 * BTC)])))
        # SALE depense dans t1 ; Bob y recoit seulement.
        assert [t.txid for t in g.depenses_de(SALE)] == ["t1"]
        assert g.depenses_de("1Bob") == ()


class CacheFactice:
    """Double du cache : sert un historique fige, sans reseau ni MongoDB."""

    def __init__(self, historiques: dict[str, list[dict]]):
        self.historiques = historiques
        self.interrogees: list[str] = []
        self.lectures_cache = 0
        self.appels_reseau = 0

    def transactions_de(self, adresse, _recuperateur):
        self.interrogees.append(adresse)
        self.appels_reseau += 1
        return self.historiques.get(adresse, [])


class TestExploration:
    def test_construit_le_graphe_saut_par_saut(self):
        cache = CacheFactice({
            SALE: [flux("t1", [(SALE, 1 * BTC)], [("1Bob", 1 * BTC)])],
            "1Bob": [flux("t2", [("1Bob", 1 * BTC)], [("1Carole", 1 * BTC)])],
        })
        graphe, propagation, rapport = explorer(
            cache, {SALE}, sauts=2, pause_s=0)

        assert len(graphe) == 2
        assert propagation.contaminations["1Carole"].saut == 2
        assert rapport.adresses_interrogees == 2

    def test_l_exploration_suit_l_argent_et_non_l_alphabet(self):
        """LE test qui compte. Trois beneficiaires, un plafond de 1 : on doit
        poursuivre celui qui porte le plus de valeur contaminee, pas le premier
        par ordre alphabetique."""
        cache = CacheFactice({
            SALE: [flux("t1", [(SALE, 111 * BTC)],
                        [("1Aaa_petite", 1 * BTC),
                         ("1Zzz_grosse", 100 * BTC),
                         ("1Mmm_moyenne", 10 * BTC)])],
            "1Zzz_grosse": [flux("t2", [("1Zzz_grosse", 100 * BTC)],
                                 [("1Suite", 100 * BTC)])],
            "1Aaa_petite": [flux("t3", [("1Aaa_petite", 1 * BTC)],
                                 [("1Impasse", 1 * BTC)])],
        })
        graphe, propagation, rapport = explorer(
            cache, {SALE}, sauts=2, plafond_par_saut=1, pause_s=0)

        # La grosse a ete poursuivie, la petite ecartee.
        assert "1Zzz_grosse" in cache.interrogees
        assert "1Aaa_petite" not in cache.interrogees
        assert "1Suite" in propagation.contaminations
        assert "1Impasse" not in propagation.contaminations
        assert rapport.adresses_ecartees_plafond == 2

    def test_le_rapport_dit_ce_qui_a_ete_ecarte(self):
        """Sans ce chiffre, on laisserait croire que le parcours est exhaustif."""
        cache = CacheFactice({
            SALE: [flux("t1", [(SALE, 3 * BTC)],
                        [("1A", 1 * BTC), ("1B", 1 * BTC), ("1C", 1 * BTC)])],
        })
        _, _, rapport = explorer(cache, {SALE}, sauts=2,
                                 plafond_par_saut=2, pause_s=0)
        assert rapport.adresses_ecartees_plafond == 1
        assert rapport.par_saut[0]["adresses_atteintes"] == 3
        assert rapport.par_saut[0]["adresses_poursuivies"] == 2

    def test_une_adresse_n_est_jamais_interrogee_deux_fois(self):
        """Chaque appel coute ~3 s de reseau : les doublons sont chers."""
        cache = CacheFactice({
            SALE: [flux("t1", [(SALE, 2 * BTC)], [("1Bob", 2 * BTC)])],
            "1Bob": [flux("t2", [("1Bob", 2 * BTC)], [(SALE, 1 * BTC),
                                                      ("1Carole", 1 * BTC)])],
        })
        explorer(cache, {SALE}, sauts=3, pause_s=0)
        assert len(cache.interrogees) == len(set(cache.interrogees))

    def test_un_historique_vide_ne_fait_pas_tomber_l_exploration(self):
        cache = CacheFactice({})
        graphe, propagation, rapport = explorer(cache, {SALE}, sauts=3, pause_s=0)
        assert len(graphe) == 0
        assert set(propagation.contaminations) == {SALE}

    def test_zero_saut_n_interroge_personne(self):
        cache = CacheFactice({SALE: [flux("t1", [(SALE, 1 * BTC)],
                                          [("1Bob", 1 * BTC)])]})
        explorer(cache, {SALE}, sauts=0, pause_s=0)
        assert cache.interrogees == []


class TestRapport:
    def test_le_rapport_est_serialisable(self):
        import json
        json.dumps(RapportExploration().as_dict())
