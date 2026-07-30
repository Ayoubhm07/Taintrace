"""Tests du parseur du flux OpenSanctions (format FollowTheMoney).

Les entites ci-dessous sont recopiees telles quelles depuis le flux reel du
29/07/2026, y compris le cas majoritaire — celui ou `currency` est absent.
"""

from __future__ import annotations

import json

from sanctions_radar.model import SOURCE_OPENSANCTIONS
from sanctions_radar.sources import opensanctions

# Cas reel : aucun champ `currency`. C'est 1 303 portefeuilles sur 2 706 (48 %).
SANS_DEVISE = {
    "id": "fr-ga-wallet-btc-bc1qwtz3zv95x2flu4w26kgfepf529z50r2sqc5zml",
    "schema": "CryptoWallet",
    "datasets": ["fr_tresor_gels_avoir"],
    "properties": {
        "publicKey": ["bc1qwtz3zv95x2flu4w26kgfepf529z50r2sqc5zml"],
        "holder": ["NK-ddgkduLoXLMdkW59mNmsKB"],
    },
}

AVEC_DEVISE = {
    "id": "ofac-wallet-xbt-1",
    "schema": "CryptoWallet",
    "datasets": ["us_ofac_sdn"],
    "properties": {
        "publicKey": ["12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h"],
        "currency": ["XBT"],
        "holder": ["YAN, Xiaobing"],
        "topics": ["sanction"],
    },
}

# Une entite peut porter plusieurs cles publiques.
MULTI_CLES = {
    "id": "multi-1",
    "schema": "CryptoWallet",
    "datasets": ["us_ofac_sdn"],
    "properties": {
        "publicKey": ["3My1ffQr5qQzmq4aBFgRqwRYqfB5zPAt8t",
                      "0x098B716B8Aaf21512996dC57EB0615e2383E2f96"],
    },
}

PAS_UN_PORTEFEUILLE = {
    "id": "NK-ddgkduLoXLMdkW59mNmsKB",
    "schema": "Person",
    "properties": {"name": ["Quelqu'un"]},
}


def _flux(*entites) -> list[bytes]:
    """Fabrique un flux de lignes JSON, comme celui que renvoie le serveur."""
    return [json.dumps(e).encode("utf-8") for e in entites]


class TestWalletsFromEntity:
    def test_devise_deduite_du_format_quand_elle_manque(self):
        # Le cas majoritaire : sans cette deduction on perdrait 48 % de la liste.
        portefeuilles = opensanctions.wallets_from_entity(SANS_DEVISE)
        assert len(portefeuilles) == 1
        assert portefeuilles[0].chain == "BTC"
        assert portefeuilles[0].source == SOURCE_OPENSANCTIONS

    def test_devise_declaree_utilisee_quand_elle_existe(self):
        portefeuilles = opensanctions.wallets_from_entity(AVEC_DEVISE)
        assert portefeuilles[0].chain == "BTC"      # XBT normalise en BTC
        assert portefeuilles[0].holder == "YAN, Xiaobing"
        assert portefeuilles[0].programs == ("sanction",)
        assert portefeuilles[0].datasets == ("us_ofac_sdn",)

    def test_une_entite_peut_porter_plusieurs_adresses(self):
        portefeuilles = opensanctions.wallets_from_entity(MULTI_CLES)
        assert {p.chain for p in portefeuilles} == {"BTC", "ETH"}

    def test_ignore_les_entites_qui_ne_sont_pas_des_portefeuilles(self):
        assert opensanctions.wallets_from_entity(PAS_UN_PORTEFEUILLE) == []

    def test_ignore_une_adresse_illisible(self):
        entite = {"id": "x", "schema": "CryptoWallet",
                  "properties": {"publicKey": ["ceci n'est pas une adresse"]}}
        assert opensanctions.wallets_from_entity(entite) == []

    def test_supporte_une_cle_publique_donnee_en_chaine(self):
        # FollowTheMoney utilise des listes, mais on ne parie pas la-dessus.
        entite = {"id": "x", "schema": "CryptoWallet",
                  "properties": {"publicKey": "12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h"}}
        assert len(opensanctions.wallets_from_entity(entite)) == 1


class TestIterCryptoEntities:
    def test_ne_rend_que_les_portefeuilles(self):
        flux = _flux(PAS_UN_PORTEFEUILLE, SANS_DEVISE, PAS_UN_PORTEFEUILLE)
        assert [e["id"] for e in opensanctions.iter_crypto_entities(flux)] \
            == [SANS_DEVISE["id"]]

    def test_compte_toutes_les_lignes_traversees(self):
        compteurs: dict = {}
        list(opensanctions.iter_crypto_entities(
            _flux(PAS_UN_PORTEFEUILLE, SANS_DEVISE), compteurs))
        assert compteurs["records"] == 2

    def test_une_ligne_json_cassee_n_arrete_pas_le_flux(self):
        compteurs: dict = {}
        flux = _flux(SANS_DEVISE) + [b"{ceci n'est pas du json"] + _flux(AVEC_DEVISE)
        entites = list(opensanctions.iter_crypto_entities(flux, compteurs))
        # On garde les deux entites valides et on trace la ligne perdue.
        assert len(entites) == 2
        assert compteurs["unreadable"] == 1

    def test_ignore_les_lignes_vides(self):
        compteurs: dict = {}
        list(opensanctions.iter_crypto_entities([b"", b"   ", b"\n"], compteurs))
        assert compteurs["records"] == 0


class TestParseStream:
    def test_deduplique_entre_entites(self):
        # Deux entites differentes qui citent la meme adresse -> une seule ligne.
        jumeau = dict(AVEC_DEVISE, id="ofac-wallet-xbt-2")
        portefeuilles, rapport = opensanctions.parse_stream(
            _flux(AVEC_DEVISE, jumeau))
        assert len(portefeuilles) == 1
        assert rapport.wallets_kept == 1

    def test_le_rapport_reflete_le_flux(self):
        flux = _flux(PAS_UN_PORTEFEUILLE, SANS_DEVISE, AVEC_DEVISE, MULTI_CLES)
        portefeuilles, rapport = opensanctions.parse_stream(flux)
        assert rapport.source == SOURCE_OPENSANCTIONS
        assert rapport.records_seen == 4        # toutes lignes confondues
        assert rapport.wallets_kept == 4        # 1 + 1 + 2
        assert len(portefeuilles) == 4

    def test_compte_les_adresses_au_format_inconnu(self):
        entite = {"id": "x", "schema": "CryptoWallet",
                  "properties": {"publicKey": ["bidon-1", "bidon-2"]}}
        _, rapport = opensanctions.parse_stream(_flux(entite))
        assert rapport.rejected_unknown_chain == 2

    def test_flux_vide(self):
        portefeuilles, rapport = opensanctions.parse_stream([])
        assert portefeuilles == []
        assert rapport.wallets_kept == 0
