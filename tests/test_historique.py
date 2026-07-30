"""Tests de la recuperation d'historique et de son repli.

Ces tests existent a cause d'un incident reel du 30/07/2026 : `mempool.space` a
cesse de repondre en pleine verification, et le rejeu — qui n'avait qu'une
source et aucun echec rapide — s'est bloque silencieusement pendant plus de
dix minutes. Le jour d'une soutenance, c'est une demonstration qui ne demarre
jamais sans que personne sache pourquoi.
"""

from __future__ import annotations

import urllib.error

import pytest

from sanctions_radar.streaming import historique
from sanctions_radar.streaming.historique import (
    HistoriqueIndisponible, Recuperateur, normaliser_blockchain_info,
)
from sanctions_radar.streaming.screening import cribler, parse_transaction

OFAC_YAN = "12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h"

# Forme reelle renvoyee par blockchain.info/rawaddr (champs superflus retires).
TX_RAWADDR = {
    "hash": "c326d6af290eb42c6e690d6d57b6c60322ae6bd3910e4d4ebd48f336e485d880",
    "block_height": 700123,
    "time": 1626000000,
    "inputs": [
        {"prev_out": {"addr": OFAC_YAN, "value": 83000000, "spent": True}},
    ],
    "out": [
        {"addr": "bc1qeandws6k5jqxsjn7dw08pfkgnd64l4sw6uv49u",
         "value": 82990000, "n": 0, "spent": False},
    ],
}


class TestNormaliserBlockchainInfo:
    def test_le_format_est_deja_celui_du_flux_direct(self):
        """C'est tout l'interet de ce repli : aucune traduction a ecrire."""
        normalisee = normaliser_blockchain_info(TX_RAWADDR)
        transaction = parse_transaction(normalisee)
        assert transaction is not None
        assert transaction.entrees[0].adresse == OFAC_YAN

    def test_une_hauteur_de_bloc_signifie_confirmee(self):
        assert normaliser_blockchain_info(TX_RAWADDR)["confirmee"] is True
        assert normaliser_blockchain_info(TX_RAWADDR)["hauteur_bloc"] == 700123

    def test_sans_hauteur_de_bloc_la_transaction_est_dans_le_mempool(self):
        en_attente = {k: v for k, v in TX_RAWADDR.items() if k != "block_height"}
        assert normaliser_blockchain_info(en_attente)["confirmee"] is False

    def test_la_transaction_normalisee_declenche_bien_une_alerte(self):
        transaction = parse_transaction(normaliser_blockchain_info(TX_RAWADDR))
        alerte = cribler(transaction, frozenset({OFAC_YAN}))
        assert alerte is not None
        assert alerte.valeur_exposee_satoshi == 83000000


class TestRepli:
    def test_la_seconde_source_prend_le_relais(self, monkeypatch):
        """LE test de l'incident : la premiere source tombe, la demo continue."""
        def premiere_en_panne(_adresse):
            raise TimeoutError("The read operation timed out")

        def seconde_ok(_adresse):
            return [normaliser_blockchain_info(TX_RAWADDR)]

        monkeypatch.setattr(historique, "SOURCES",
                            (("source-en-panne", premiere_en_panne),
                             ("source-de-repli", seconde_ok)))

        transactions, source = Recuperateur().transactions_de(OFAC_YAN)
        assert len(transactions) == 1
        assert source == "source-de-repli"

    def test_la_premiere_source_est_privilegiee_quand_elle_repond(self, monkeypatch):
        monkeypatch.setattr(historique, "SOURCES",
                            (("preferee", lambda _a: [{"hash": "x"}]),
                             ("repli", lambda _a: [{"hash": "y"}])))
        transactions, source = Recuperateur().transactions_de(OFAC_YAN)
        assert source == "preferee"
        assert transactions[0]["hash"] == "x"


class TestEchecRapide:
    def test_abandon_apres_trois_echecs_consecutifs(self, monkeypatch):
        """Sans cette borne, le rejeu parcourait 72 adresses a 45 s de delai,
        soit 54 minutes de blocage muet."""
        def toujours_en_panne(_adresse):
            raise urllib.error.URLError("connexion refusee")

        monkeypatch.setattr(historique, "SOURCES", (("morte", toujours_en_panne),))
        recuperateur = Recuperateur(max_echecs=3)

        assert recuperateur.transactions_de("a") == ([], None)
        assert recuperateur.transactions_de("b") == ([], None)
        with pytest.raises(HistoriqueIndisponible) as echec:
            recuperateur.transactions_de("c")

        # Le message doit nommer la cause : c'est ce qui manquait le jour de
        # l'incident.
        assert "connexion refusee" in str(echec.value)
        assert "morte" in str(echec.value)

    def test_un_succes_remet_le_compteur_a_zero(self, monkeypatch):
        etat = {"echouer": True}

        def intermittente(_adresse):
            if etat["echouer"]:
                raise TimeoutError("delai depasse")
            return [{"hash": "ok"}]

        monkeypatch.setattr(historique, "SOURCES", (("intermittente", intermittente),))
        recuperateur = Recuperateur(max_echecs=3)

        recuperateur.transactions_de("a")
        recuperateur.transactions_de("b")
        assert recuperateur.echecs_consecutifs == 2

        etat["echouer"] = False
        recuperateur.transactions_de("c")
        assert recuperateur.echecs_consecutifs == 0

    def test_une_adresse_sans_historique_n_est_pas_une_panne(self, monkeypatch):
        """Nuance : une adresse inconnue des sources n'est pas une source morte.
        Elle compte quand meme comme un echec, faute de pouvoir distinguer."""
        monkeypatch.setattr(historique, "SOURCES", (("vide", lambda _a: []),))
        transactions, source = Recuperateur(max_echecs=99).transactions_de("a")
        assert transactions == [] and source is None

    def test_le_delai_est_court_par_construction(self):
        """Une source qui ne repond pas en quinze secondes est en panne, pas
        lente. Le delai de 45 s de la premiere version rendait l'echec invisible."""
        assert historique.DELAI_S <= 15
