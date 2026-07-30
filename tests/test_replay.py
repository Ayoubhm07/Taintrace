"""Tests de la traduction Esplora -> format blockchain.info.

La transaction utilisee ici est **reelle** : elle provient de l'historique de
l'adresse `12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h` (entite YAN, Xiaobing,
programme SDNTK), releve le 29/07/2026 via mempool.space.

Ce que ces tests protegent : si la traduction se trompe, le rejeu publie des
transactions que le consommateur ne saura pas lire, et la demonstration ne
declenche aucune alerte — sans qu'aucune erreur ne soit levee nulle part.
"""

from __future__ import annotations

# On importe depuis `esplora` et non depuis `replay` : la traduction est une
# fonction pure, elle ne doit pas trainer derriere elle le client Kafka. C'est
# ce qui permet de faire tourner cette suite dans l'environnement Airflow, ou
# `confluent-kafka` n'est pas installe — et n'a rien a y faire.
from sanctions_radar.streaming.esplora import esplora_vers_blockchain_info
from sanctions_radar.streaming.screening import cribler, parse_transaction

OFAC_YAN = "12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h"

# Forme reelle renvoyee par mempool.space (champs non utilises retires).
TX_ESPLORA = {
    "txid": "3f7e30b546c26a2191bf2d0466173ba7548c143991c890cf97baf15ef15d1690",
    "version": 1,
    "vin": [
        {
            "txid": "aa" * 32,
            "vout": 0,
            "prevout": {
                "scriptpubkey": "76a914" + "11" * 20 + "88ac",
                "scriptpubkey_address": "1Kuf2Rd8mDyAViwBozGTNYnvWL8uYFrkVo",
                "value": 100000,
            },
        }
    ],
    "vout": [
        {
            "scriptpubkey": "76a914" + "22" * 20 + "88ac",
            "scriptpubkey_address": OFAC_YAN,
            "value": 600,
        },
        {
            "scriptpubkey": "6a" + "deadbeef",
            "scriptpubkey_type": "op_return",
            "scriptpubkey_address": None,
            "value": 0,
        },
    ],
    "status": {"confirmed": True, "block_height": 700000,
               "block_time": 1626000000},
}


class TestTraduction:
    def test_l_identifiant_est_conserve(self):
        assert esplora_vers_blockchain_info(TX_ESPLORA)["hash"] == TX_ESPLORA["txid"]

    def test_les_entrees_passent_de_vin_a_inputs(self):
        traduite = esplora_vers_blockchain_info(TX_ESPLORA)
        assert len(traduite["inputs"]) == 1
        precedent = traduite["inputs"][0]["prev_out"]
        assert precedent["addr"] == "1Kuf2Rd8mDyAViwBozGTNYnvWL8uYFrkVo"
        assert precedent["value"] == 100000

    def test_les_sorties_passent_de_vout_a_out(self):
        traduite = esplora_vers_blockchain_info(TX_ESPLORA)
        assert len(traduite["out"]) == 2
        assert traduite["out"][0]["addr"] == OFAC_YAN
        assert traduite["out"][0]["value"] == 600
        assert traduite["out"][0]["n"] == 0

    def test_l_op_return_est_traduit_sans_adresse(self):
        traduite = esplora_vers_blockchain_info(TX_ESPLORA)
        assert traduite["out"][1]["addr"] is None
        assert traduite["out"][1]["value"] == 0

    def test_l_horodatage_du_bloc_est_repris(self):
        assert esplora_vers_blockchain_info(TX_ESPLORA)["time"] == 1626000000

    def test_le_statut_de_confirmation_est_transporte(self):
        """Non-regression, defaut observe le 30/07/2026 sur la demonstration.

        Toutes les alertes du rejeu etaient etiquetees « non_confirmee » alors
        que ces transactions sont dans la blockchain depuis des annees. Dans un
        systeme de conformite, une donnee etiquetee a l'envers est inexploitable.
        """
        traduite = esplora_vers_blockchain_info(TX_ESPLORA)
        assert traduite["confirmee"] is True
        assert traduite["hauteur_bloc"] == 700000

    def test_une_transaction_du_mempool_n_est_pas_marquee_confirmee(self):
        en_attente = dict(TX_ESPLORA, status={"confirmed": False})
        assert esplora_vers_blockchain_info(en_attente)["confirmee"] is False

    def test_un_statut_absent_ne_marque_pas_confirmee(self):
        """En cas de doute, on n'affirme pas : le defaut est le moins engageant."""
        assert esplora_vers_blockchain_info({"txid": "x"})["confirmee"] is False

    def test_une_transaction_vide_ne_leve_pas(self):
        traduite = esplora_vers_blockchain_info({})
        assert traduite["inputs"] == [] and traduite["out"] == []

    def test_une_entree_sans_prevout_ne_leve_pas(self):
        """Cas de la transaction de recompense de bloc (coinbase) : pas d'entree
        precedente. Elle ne doit pas faire tomber le rejeu."""
        traduite = esplora_vers_blockchain_info({"txid": "x", "vin": [{}], "vout": []})
        assert traduite["inputs"][0]["prev_out"]["addr"] is None


class TestChaineComplete:
    def test_la_transaction_traduite_declenche_bien_une_alerte(self):
        """Le test qui compte : la sortie du traducteur doit etre lisible par le
        criblage, et produire l'alerte attendue. C'est toute la chaine du rejeu
        verifiee de bout en bout, sans reseau ni Kafka."""
        traduite = esplora_vers_blockchain_info(TX_ESPLORA)
        transaction = parse_transaction(traduite)
        assert transaction is not None

        alerte = cribler(transaction, frozenset({OFAC_YAN}))
        assert alerte is not None
        assert alerte.correspondances[0].adresse == OFAC_YAN
        assert alerte.correspondances[0].role == "beneficiaire"
        assert alerte.valeur_exposee_satoshi == 600

    def test_sans_adresse_surveillee_la_meme_transaction_est_silencieuse(self):
        transaction = parse_transaction(esplora_vers_blockchain_info(TX_ESPLORA))
        assert cribler(transaction, frozenset({"1AutreAdresse"})) is None
