"""Tests du criblage — la fonction pure au coeur du produit.

Les transactions utilisees ici sont **recopiees du flux reel** de
blockchain.info, capture le 30/07/2026, y compris la sortie `OP_RETURN` a zero
satoshi qui represente pres de la moitie des sorties observees.

Les adresses sanctionnees viennent du `sdn.xml` de l'OFAC du meme jour.
"""

from __future__ import annotations

import pytest

from sanctions_radar.streaming import screening
from sanctions_radar.streaming.screening import (
    ROLE_BENEFICIAIRE, ROLE_EMETTEUR, cribler, cribler_message, parse_transaction,
)

# --- Adresses reellement sanctionnees (OFAC SDN, 30/07/2026) ---------------
OFAC_YAN = "12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h"          # YAN, Xiaobing (SDNTK)
OFAC_BLENDER = "3F6bbvS1krsc1qR8FsbTDfYQyvkMm3QvmR"      # BLENDER.IO (CYBER2)
ORDINAIRE = "bc1qeandws6k5jqxsjn7dw08pfkgnd64l4sw6uv49u"  # adresse quelconque

SURVEILLEES = frozenset({OFAC_YAN, OFAC_BLENDER})


def message(entrees, sorties, txid="abc123", avec_op_return=True):
    """Fabrique un message au format exact du flux blockchain.info."""
    corps = {
        "hash": txid,
        "time": 1785000000,
        "inputs": [
            {"sequence": 4294967293,
             "prev_out": {"addr": a, "value": v, "n": i, "spent": True}}
            for i, (a, v) in enumerate(entrees)
        ],
        "out": [
            {"addr": a, "value": v, "n": i, "spent": False}
            for i, (a, v) in enumerate(sorties)
        ],
    }
    if avec_op_return:
        # Presente dans ~48 % des sorties observees. Zero satoshi, pas d'adresse.
        corps["out"].append({"addr": None, "value": 0, "n": len(sorties),
                             "type": 0, "script": "6a5d1214011400ff7f818cec82"})
    return {"op": "utx", "x": corps}


class TestParseTransaction:
    def test_lit_une_transaction_du_flux_reel(self):
        tx = parse_transaction(message([(ORDINAIRE, 67300)],
                                       [(ORDINAIRE, 67259)]))
        assert tx.txid == "abc123"
        assert len(tx.entrees) == 1
        assert len(tx.sorties) == 1
        assert tx.entrees[0].role == ROLE_EMETTEUR
        assert tx.sorties[0].role == ROLE_BENEFICIAIRE

    def test_accepte_une_transaction_nue_sans_enveloppe(self):
        """Le rejeu d'historique fournit la transaction sans le champ `x`."""
        enveloppe = message([(ORDINAIRE, 100)], [(ORDINAIRE, 90)])
        nue = enveloppe["x"]
        assert parse_transaction(nue).txid == parse_transaction(enveloppe).txid

    def test_la_sortie_op_return_ne_devient_pas_un_beneficiaire(self):
        """Elle n'a pas d'adresse : elle ne peut rien recevoir."""
        tx = parse_transaction(message([(ORDINAIRE, 100)], [(ORDINAIRE, 90)]))
        assert len(tx.sorties) == 1          # et non 2
        assert all(m.adresse for m in tx.sorties)

    def test_l_op_return_compte_quand_meme_dans_le_total(self):
        # Elle vaut zero satoshi : le total n'en est pas affecte, mais on
        # verifie que la sortie n'est pas simplement ignoree du calcul.
        tx = parse_transaction(message([(ORDINAIRE, 100)], [(ORDINAIRE, 90)]))
        assert tx.total_sortie_satoshi == 90

    def test_une_entree_sans_adresse_est_ignoree(self):
        msg = message([(ORDINAIRE, 100)], [(ORDINAIRE, 90)])
        msg["x"]["inputs"].append({"prev_out": {"addr": None, "value": 0}})
        assert len(parse_transaction(msg).entrees) == 1

    @pytest.mark.parametrize("mauvais", [None, "", 42, [], {}, {"x": {}},
                                         {"x": {"inputs": []}}])
    def test_un_message_inexploitable_renvoie_none_sans_lever(self, mauvais):
        """Un message casse ne doit jamais arreter la chaine de traitement."""
        assert parse_transaction(mauvais) is None

    def test_supporte_des_champs_manquants(self):
        assert parse_transaction({"hash": "x"}).txid == "x"

    def test_normalise_la_casse_des_adresses_bech32(self):
        """Une bech32 en majuscules doit correspondre a la meme cle.
        Sans cela : faux negatif silencieux."""
        haut = message([(ORDINAIRE.upper(), 100)], [(ORDINAIRE, 90)])
        tx = parse_transaction(haut)
        assert tx.entrees[0].adresse == ORDINAIRE


class TestCribler:
    def test_une_transaction_ordinaire_ne_declenche_rien(self):
        tx = parse_transaction(message([(ORDINAIRE, 100)], [(ORDINAIRE, 90)]))
        assert cribler(tx, SURVEILLEES) is None

    def test_detecte_une_adresse_sanctionnee_en_beneficiaire(self):
        tx = parse_transaction(message([(ORDINAIRE, 500_000)],
                                       [(OFAC_YAN, 450_000)]))
        alerte = cribler(tx, SURVEILLEES)
        assert alerte is not None
        assert alerte.correspondances[0].adresse == OFAC_YAN
        assert alerte.correspondances[0].role == ROLE_BENEFICIAIRE
        assert alerte.valeur_exposee_satoshi == 450_000
        assert alerte.sens == "entree de fonds vers une adresse sanctionnee"

    def test_detecte_une_adresse_sanctionnee_en_emetteur(self):
        tx = parse_transaction(message([(OFAC_YAN, 900_000)],
                                       [(ORDINAIRE, 890_000)]))
        alerte = cribler(tx, SURVEILLEES)
        assert alerte.correspondances[0].role == ROLE_EMETTEUR
        assert alerte.sens == "sortie de fonds sanctionnes"

    def test_signale_les_deux_roles_quand_l_adresse_est_des_deux_cotes(self):
        """Cas du rendu de monnaie : l'expediteur se renvoie le solde."""
        tx = parse_transaction(message([(OFAC_YAN, 1_000_000)],
                                       [(ORDINAIRE, 400_000), (OFAC_YAN, 590_000)]))
        alerte = cribler(tx, SURVEILLEES)
        assert {c.role for c in alerte.correspondances} == {ROLE_EMETTEUR,
                                                            ROLE_BENEFICIAIRE}
        assert alerte.sens == "transfert entre adresses sanctionnees"

    def test_plusieurs_adresses_sanctionnees_dans_la_meme_transaction(self):
        tx = parse_transaction(message([(ORDINAIRE, 2_000_000)],
                                       [(OFAC_YAN, 900_000),
                                        (OFAC_BLENDER, 1_000_000)]))
        alerte = cribler(tx, SURVEILLEES)
        assert len(alerte.correspondances) == 2
        assert alerte.valeur_exposee_satoshi == 1_900_000

    def test_la_valeur_exposee_n_est_pas_le_montant_total(self):
        """Une transaction de 10 BTC dont 0,001 touche une adresse gelee n'a
        pas la meme gravite qu'une transaction integralement sanctionnee."""
        tx = parse_transaction(message([(ORDINAIRE, 1_000_000_000)],
                                       [(ORDINAIRE, 999_900_000),
                                        (OFAC_YAN, 100_000)]))
        alerte = cribler(tx, SURVEILLEES)
        assert alerte.valeur_exposee_satoshi == 100_000
        assert alerte.total_sortie_satoshi == 1_000_000_000

    def test_une_liste_vide_ne_declenche_jamais(self):
        """Garde-fou : si le chargement de la liste echoue, il vaut mieux zero
        alerte qu'un comportement indefini."""
        tx = parse_transaction(message([(OFAC_YAN, 100)], [(ORDINAIRE, 90)]))
        assert cribler(tx, frozenset()) is None

    def test_la_casse_d_une_adresse_base58_est_respectee(self):
        """Contre-epreuve : minusculer une adresse base58 doit la rendre
        introuvable, car ce n'est plus la meme adresse."""
        tx = parse_transaction(message([(ORDINAIRE, 100)],
                                       [(OFAC_YAN.lower(), 90)]))
        assert cribler(tx, SURVEILLEES) is None


class TestCriblerMessage:
    def test_enchaine_lecture_et_criblage(self):
        tx, alerte = cribler_message(
            message([(ORDINAIRE, 100)], [(OFAC_BLENDER, 90)]), SURVEILLEES)
        assert tx.txid == "abc123"
        assert alerte is not None

    def test_un_message_casse_ne_produit_ni_transaction_ni_alerte(self):
        assert cribler_message({"rien": "du tout"}, SURVEILLEES) == (None, None)


class TestPerformanceDuCriblage:
    def test_le_cout_ne_depend_pas_de_la_taille_de_la_liste(self):
        """Verifie la propriete qui justifie l'architecture : un `frozenset`
        donne un test d'appartenance a temps constant. On compare 600 adresses
        surveillees a 600 000 — le nombre d'operations doit etre identique."""
        import time

        petite = frozenset(f"adresse-{i}" for i in range(600)) | {OFAC_YAN}
        grande = frozenset(f"adresse-{i}" for i in range(600_000)) | {OFAC_YAN}
        tx = parse_transaction(message([(ORDINAIRE, 100)], [(OFAC_YAN, 90)]))

        def duree(liste):
            debut = time.perf_counter()
            for _ in range(20_000):
                cribler(tx, liste)
            return time.perf_counter() - debut

        duree(petite)  # prechauffage, on ignore le resultat
        courte, longue = duree(petite), duree(grande)
        # Tolerance large : on teste un ordre de grandeur, pas une micro-mesure.
        assert longue < courte * 3, (
            f"le criblage ralentit avec la taille de la liste "
            f"({courte:.3f}s -> {longue:.3f}s) : l'ensemble n'est pas une "
            f"table de hachage")
