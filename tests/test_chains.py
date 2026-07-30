"""Tests du noyau de reconnaissance d'adresses.

Toutes les adresses utilisees ici sont **reelles** : elles ont ete extraites le
29/07/2026 du `sdn.csv` de l'OFAC et du flux OpenSanctions. Tester sur des
adresses inventees ne prouverait rien, puisque c'est precisement la conformite
aux formats reels qu'on cherche a garantir.
"""

from __future__ import annotations

import pytest

from sanctions_radar import chains

# --- Adresses reelles, source OFAC SDN du 29/07/2026 -----------------------
BTC_P2PKH = "12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h"       # YAN, Xiaobing (SDNTK)
BTC_P2PKH_2 = "1Kuf2Rd8mDyAViwBozGTNYnvWL8uYFrkVo"     # YAN, Xiaobing (SDNTK)
ETH_LAZARUS = "0x098B716B8Aaf21512996dC57EB0615e2383E2f96"  # LAZARUS GROUP (DPRK3)
TRX_USDT = "TA3941uFAvmVibSkQ6fMJXxmaSNovX86mz"        # CHEIL CREDIT BANK (DPRK4)

# --- Adresses reelles, source OpenSanctions (fr_tresor_gels_avoir) ---------
BTC_P2SH = "3My1ffQr5qQzmq4aBFgRqwRYqfB5zPAt8t"
BTC_BECH32 = "bc1qwtz3zv95x2flu4w26kgfepf529z50r2sqc5zml"
BTC_BECH32_2 = "bc1qwxqxd25yk2dtw2ml04vxj9atq3huv4rdytf6vt"


class TestDetectChain:
    """La detection par format, seule issue pour les 1 303 portefeuilles
    d'OpenSanctions qui ne declarent aucune devise."""

    @pytest.mark.parametrize("address", [BTC_P2PKH, BTC_P2PKH_2, BTC_P2SH,
                                         BTC_BECH32, BTC_BECH32_2])
    def test_reconnait_les_quatre_formats_bitcoin(self, address):
        assert chains.detect_chain(address) == "BTC"

    def test_reconnait_ethereum(self):
        assert chains.detect_chain(ETH_LAZARUS) == "ETH"

    def test_reconnait_tron(self):
        assert chains.detect_chain(TRX_USDT) == "TRX"

    def test_rejette_une_somme_de_controle_fausse(self):
        """Un caractere modifie doit invalider l'adresse.

        C'est le test qui compte le plus : sans verification de somme de
        controle, une faute de frappe dans une source entrerait dans la liste
        de criblage et n'y correspondrait jamais a rien.
        """
        corrompue = BTC_P2PKH[:-1] + ("a" if BTC_P2PKH[-1] != "a" else "b")
        assert chains.detect_chain(corrompue) is None

    def test_rejette_un_bech32_corrompu(self):
        corrompu = BTC_BECH32[:-1] + ("q" if BTC_BECH32[-1] != "q" else "p")
        assert chains.detect_chain(corrompu) is None

    @pytest.mark.parametrize("valeur", ["", "   ", "pas-une-adresse",
                                        "0x1234", "1111111111111111"])
    def test_rejette_les_entrees_invalides(self, valeur):
        assert chains.detect_chain(valeur) is None

    def test_tolere_les_espaces_autour(self):
        assert chains.detect_chain(f"  {BTC_P2PKH}  ") == "BTC"

    def test_bech32_refuse_la_casse_melangee(self):
        """La specification BIP-173 interdit de melanger les casses."""
        melange = BTC_BECH32[:10].upper() + BTC_BECH32[10:]
        assert chains.detect_chain(melange) is None


class TestNormaliseCurrency:
    """OFAC ecrit XBT, OpenSanctions ecrit XBT *et* BTC (mesure : 523 + 50).
    Sans normalisation, la meme adresse existerait sous deux chaines."""

    @pytest.mark.parametrize("brut", ["XBT", "btc", " Bitcoin ", "BTC"])
    def test_les_alias_du_bitcoin_convergent(self, brut):
        assert chains.normalise_currency(brut) == "BTC"

    def test_devise_inconnue_renvoie_none(self):
        assert chains.normalise_currency("MONNAIE-DE-SINGE") is None

    def test_valeur_absente_renvoie_none(self):
        assert chains.normalise_currency(None) is None


class TestCanonicalAddress:
    """La casse n'a pas le meme sens selon la famille d'adresse. Se tromper
    ici, c'est produire des faux negatifs silencieux au criblage."""

    def test_base58_conserve_la_casse(self):
        # Minusculer une adresse base58 casserait sa somme de controle.
        assert chains.canonical_address("BTC", BTC_P2PKH) == BTC_P2PKH

    def test_ethereum_est_minuscule(self):
        assert chains.canonical_address("ETH", ETH_LAZARUS) == ETH_LAZARUS.lower()

    def test_deux_ecritures_ethereum_donnent_la_meme_cle(self):
        a = chains.canonical_address("ETH", ETH_LAZARUS)
        b = chains.canonical_address("ETH", ETH_LAZARUS.upper().replace("0X", "0x"))
        assert a == b

    def test_bech32_est_minuscule(self):
        assert chains.canonical_address("BTC", BTC_BECH32.upper()) == BTC_BECH32


class TestResolveChain:
    """Deux questions distinctes, deux regles distinctes :
    - "quelle chaine ?"           -> la source declare, elle fait foi ;
    - "l'adresse est-elle vraie ?" -> la somme de controle decide, pas la source.
    """

    def test_la_devise_declaree_prime(self):
        verdict = chains.resolve_chain("XBT", BTC_P2PKH)
        assert verdict.chain == "BTC"
        assert verdict.disagreement is False
        assert verdict.validated is True

    def test_repli_sur_le_format_quand_la_devise_manque(self):
        # Le cas des 1 303 portefeuilles OpenSanctions sans champ `currency`.
        verdict = chains.resolve_chain(None, BTC_BECH32)
        assert verdict.chain == "BTC"
        assert verdict.validated is True

    def test_un_jeton_sur_sa_chaine_hote_n_est_pas_un_desaccord(self):
        # USDT circule sur Tron : l'adresse est au format Tron, ce qui est normal.
        verdict = chains.resolve_chain("USDT", TRX_USDT)
        assert verdict.chain == "USDT"
        assert verdict.disagreement is False

    def test_signale_une_vraie_incoherence(self):
        # Une adresse Bitcoin annoncee comme ethereum : on garde la declaration
        # mais on leve le drapeau, pour que ca se voie en base.
        verdict = chains.resolve_chain("ETH", BTC_P2PKH)
        assert verdict.chain == "ETH"
        assert verdict.disagreement is True

    def test_ni_devise_ni_format_reconnu(self):
        verdict = chains.resolve_chain(None, "n'importe quoi")
        assert verdict.chain is None

    # --- Non-regression : le bug trouve par les tests le 30/07/2026 ---------

    def test_une_devise_declaree_ne_repare_pas_une_somme_de_controle_fausse(self):
        """Regression. La regle "la source fait foi" court-circuitait la
        verification : une adresse Bitcoin mal saisie entrait dans la liste de
        criblage au seul motif qu'OFAC avait ecrit "XBT" a cote. Elle n'aurait
        jamais correspondu a quoi que ce soit sur la chaine."""
        faussee = BTC_P2PKH[:-1] + "X"
        verdict = chains.resolve_chain("XBT", faussee)
        assert verdict.chain is None

    def test_une_famille_exotique_est_acceptee_sur_parole_mais_signalee(self):
        """On ne sait pas verifier une adresse Solana. La refuser ferait perdre
        de vraies adresses sanctionnees ; l'accepter en silence serait mentir.
        On l'accepte en marquant `validated=False`."""
        verdict = chains.resolve_chain("SOL", "9WzDXwBbmkg8ZTbNMqUxvQRAyrZzDsGYdLVL9zYtAWWM")
        assert verdict.chain == "SOL"
        assert verdict.validated is False

    def test_une_famille_verifiable_n_est_jamais_acceptee_sur_parole(self):
        assert "BTC" in chains.VALIDATABLE_CHAINS
        assert chains.resolve_chain("BTC", "1AdresseQuiNExistePas").chain is None


class TestFormatsIndiscernables:
    """Le drapeau d'incoherence ne doit se lever que sur de VRAIES anomalies.

    Sur les 951 portefeuilles OFAC du 30/07/2026, une regle naive levait
    12 alertes dont 11 etaient des faits normaux de l'ecosysteme. Un signal
    qui crie pour rien est un signal qu'un analyste cesse de regarder.
    """

    def test_usdt_sur_une_adresse_bitcoin_est_normal(self):
        # USDT-Omni circule sur Bitcoin. Mesure : 7 cas dans la liste SDN
        # (SUEX, CHATEX, GARANTEX).
        verdict = chains.resolve_chain("USDT", BTC_P2PKH)
        assert verdict.chain == "USDT"
        assert verdict.disagreement is False

    def test_bitcoin_cash_partage_le_format_de_bitcoin(self):
        # Un BCH au format herite est bit pour bit un BTC : indiscernable.
        assert chains.resolve_chain("BCH", BTC_P2PKH).disagreement is False

    def test_bitcoin_sv_partage_le_format_de_bitcoin(self):
        assert chains.resolve_chain("BSV", BTC_P2PKH).disagreement is False

    def test_ethereum_classic_partage_le_format_d_ethereum(self):
        assert chains.resolve_chain("ETC", ETH_LAZARUS).disagreement is False

    def test_une_vraie_anomalie_reste_signalee(self):
        # Adresse Tron annoncee comme bitcoin : la aussi c'est mesure, une
        # occurrence reelle dans la liste SDN. Celle-la doit remonter.
        verdict = chains.resolve_chain("XBT", TRX_USDT)
        assert verdict.chain == "BTC"
        assert verdict.disagreement is True

    def test_le_cashaddr_est_accepte_sans_pouvoir_etre_verifie(self):
        # Format CashAddr de Bitcoin Cash : on ne sait pas le verifier, mais le
        # refuser ferait perdre 6 adresses reellement sanctionnees.
        verdict = chains.resolve_chain("BCH", "qpf2cphc5dkuclkqur7lhj2yuqq9pk3hmukle77vhq")
        assert verdict.chain == "BCH"
        assert verdict.validated is False
