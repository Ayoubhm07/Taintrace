"""Tests des alertes, de la gravite et des notifications.

Ce que ces tests protegent : la correction de la **fatigue d'alerte**. Une
transaction touchant onze adresses produisait onze alertes ; elle doit
desormais en produire **une**, contenant onze correspondances.
"""

from __future__ import annotations

import json

import pytest

from sanctions_radar.streaming import gravite as niveaux
from sanctions_radar.streaming import notifications
from sanctions_radar.streaming.alerts import (
    CONFIRMEE, NON_CONFIRMEE, construire_alerte, identifiant_dossier,
)
from sanctions_radar.streaming.screening import (
    Alerte, Correspondance, ROLE_BENEFICIAIRE, ROLE_EMETTEUR,
)

BTC = 100_000_000
OFAC_YAN = "12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h"
DEDUITE = "1NNX32J8prJSai3PHV3aiWs4mW9GPfNqcF"   # revelee par co-depense


def alerte(correspondances, exposee=None, total=10 * BTC):
    return Alerte(
        txid="abc123",
        correspondances=tuple(correspondances),
        total_sortie_satoshi=total,
        valeur_exposee_satoshi=(exposee if exposee is not None
                                else sum(c.valeur_satoshi for c in correspondances)),
    )


def corr(adresse, valeur, role=ROLE_BENEFICIAIRE):
    return Correspondance(adresse=adresse, role=role, valeur_satoshi=valeur)


# ==========================================================================
# La gravite
# ==========================================================================

class TestGravite:
    def test_une_adresse_officielle_est_toujours_critique(self):
        """Meme 600 satoshis : une adresse publiee par une autorite engage une
        obligation legale, quel que soit le montant."""
        assert niveaux.evaluer(600, touche_liste_officielle=True) == niveaux.CRITIQUE

    def test_les_seuils_de_valeur(self):
        assert niveaux.evaluer(2 * BTC, False) == niveaux.HAUTE
        assert niveaux.evaluer(1 * BTC, False) == niveaux.HAUTE
        assert niveaux.evaluer(BTC // 50, False) == niveaux.MOYENNE
        assert niveaux.evaluer(1000, False) == niveaux.BASSE

    def test_les_seuils_sont_parametrables(self):
        """Aucune autorite ne publie de seuil : ce sont des choix."""
        assert niveaux.evaluer(5000, False, seuil_haute=1000) == niveaux.HAUTE

    def test_l_agregation_retient_le_plus_grave(self):
        """Un dossier contenant un fait critique reste critique, meme noye
        dans vingt faits mineurs. Jamais de moyenne."""
        assert niveaux.plus_grave(niveaux.BASSE, niveaux.CRITIQUE) == niveaux.CRITIQUE
        assert niveaux.plus_grave(niveaux.HAUTE, niveaux.MOYENNE) == niveaux.HAUTE

    def test_le_rang_permet_de_trier_la_file(self):
        ordre = sorted([niveaux.MOYENNE, niveaux.CRITIQUE, niveaux.BASSE,
                        niveaux.HAUTE], key=niveaux.rang)
        assert ordre == [niveaux.CRITIQUE, niveaux.HAUTE,
                         niveaux.MOYENNE, niveaux.BASSE]


# ==========================================================================
# Le regroupement — LE defaut corrige
# ==========================================================================

class TestRegroupement:
    def test_une_transaction_touchant_onze_adresses_produit_UNE_alerte(self):
        """LE test de non-regression. Constat du 31/07/2026 : une transaction
        generait onze alertes distinctes."""
        onze = [corr(f"1Adresse{i}", 1000) for i in range(11)]
        document = construire_alerte(
            alerte(onze), "direct", 0.05, {}, frozenset())
        assert document["nb_correspondances"] == 11
        assert len(document["adresses"]) == 11
        # Mais c'est UN document, avec UNE cle : le txid.
        assert document["txid"] == "abc123"

    def test_le_dossier_regroupe_par_entite(self):
        """Un analyste travaille sur « Xiaobing YAN », pas sur trente adresses."""
        assert identifiant_dossier("Xiaobing YAN", OFAC_YAN) == "entite:xiaobing-yan"

    def test_les_accents_ne_cassent_pas_l_identifiant(self):
        assert identifiant_dossier("Société Générale", "1X") == "entite:societe-generale"

    def test_sans_detenteur_l_adresse_fait_office_d_entite(self):
        assert identifiant_dossier(None, "1Xyz") == "adresse:1Xyz"

    def test_un_detenteur_vide_retombe_sur_l_adresse(self):
        assert identifiant_dossier("   ", "1Xyz") == "adresse:1Xyz"

    def test_deux_adresses_de_la_meme_entite_donnent_le_meme_dossier(self):
        a = identifiant_dossier("Xiaobing YAN", "1AAA")
        b = identifiant_dossier("Xiaobing YAN", "1BBB")
        assert a == b


# ==========================================================================
# Le document d'alerte
# ==========================================================================

class TestConstruireAlerte:
    def test_distingue_liste_officielle_et_deduction(self):
        """Une adresse deduite par co-depense represente le meme risque, mais
        ce n'est pas la meme affirmation : elle ne declenche pas CRITIQUE."""
        document = construire_alerte(
            alerte([corr(DEDUITE, 5 * BTC)]), "direct", 0.05,
            {DEDUITE: "Xiaobing YAN"}, officielles=frozenset())
        assert document["touche_liste_officielle"] is False
        assert document["gravite"] == niveaux.HAUTE      # sur la valeur seule

        officiel = construire_alerte(
            alerte([corr(OFAC_YAN, 600)]), "direct", 0.05,
            {OFAC_YAN: "Xiaobing YAN"}, officielles=frozenset({OFAC_YAN}))
        assert officiel["touche_liste_officielle"] is True
        assert officiel["gravite"] == niveaux.CRITIQUE   # malgre 600 satoshis

    def test_conserve_le_detail_des_correspondances(self):
        document = construire_alerte(
            alerte([corr(OFAC_YAN, 1000, ROLE_EMETTEUR),
                    corr("1Autre", 2000, ROLE_BENEFICIAIRE)]),
            "rejeu", 0.1, {OFAC_YAN: "Xiaobing YAN"}, frozenset({OFAC_YAN}))
        roles = {c["role"] for c in document["correspondances"]}
        assert roles == {ROLE_EMETTEUR, ROLE_BENEFICIAIRE}
        assert document["correspondances"][0]["detenteur"] == "Xiaobing YAN"

    def test_le_statut_de_confirmation_est_transporte(self):
        d = construire_alerte(alerte([corr("1A", 100)]), "rejeu", 0.1, {},
                              frozenset(), statut_confirmation=CONFIRMEE)
        assert d["statut_confirmation"] == CONFIRMEE

    def test_un_statut_inconnu_retombe_sur_le_plus_prudent(self):
        d = construire_alerte(alerte([corr("1A", 100)]), "direct", 0.1, {},
                              frozenset(), statut_confirmation="n_importe_quoi")
        assert d["statut_confirmation"] == NON_CONFIRMEE

    def test_les_entites_sont_dedupliquees(self):
        d = construire_alerte(
            alerte([corr("1A", 100), corr("1B", 200), corr("1C", 300)]),
            "direct", 0.1,
            {"1A": "Xiaobing YAN", "1B": "Xiaobing YAN", "1C": "Autre Entite"},
            frozenset())
        assert d["entites"] == ["Autre Entite", "Xiaobing YAN"]


# ==========================================================================
# Les notifications
# ==========================================================================

class TestNotifications:
    def test_seule_la_gravite_suffisante_reveille_quelqu_un(self):
        """Tout est trace en base ; seul ce qui depasse le seuil part en
        notification. Notifier chaque fait mineur fait ignorer les graves."""
        assert notifications.merite_notification(niveaux.CRITIQUE, niveaux.HAUTE)
        assert notifications.merite_notification(niveaux.HAUTE, niveaux.HAUTE)
        assert not notifications.merite_notification(niveaux.MOYENNE, niveaux.HAUTE)
        assert not notifications.merite_notification(niveaux.BASSE, niveaux.HAUTE)

    def test_le_message_est_court_et_plat(self):
        """Un message de notification doit tenir a l'ecran et dire quoi faire.
        Le detail reste en base."""
        message = notifications.formater({
            "dossier_id": "entite:xiaobing-yan", "gravite": niveaux.CRITIQUE,
            "entite": "Xiaobing YAN", "nb_alertes": 3,
            "valeur_exposee_satoshi": 913_43_000_000,
            "derniere_transaction": "abc", "adresses": ["1A"] * 20,
            "statut": "nouvelle"})
        json.dumps(message)                       # serialisable
        assert len(message["adresses"]) == 5      # tronque
        assert message["valeur_exposee_btc"] == pytest.approx(913.43)

    def test_l_ecriture_dans_la_file_fonctionne(self, tmp_path, monkeypatch):
        monkeypatch.setattr(notifications, "REPERTOIRE_FILE", tmp_path)
        resultat = notifications.notifier(
            {"dossier_id": "entite:test", "gravite": niveaux.CRITIQUE,
             "entite": "Test", "nb_alertes": 1, "valeur_exposee_satoshi": BTC,
             "adresses": ["1A"], "statut": "nouvelle"},
            webhook="")
        assert resultat.fichier is True
        lignes = (tmp_path / notifications.FICHIER_FILE).read_text(
            encoding="utf-8").strip().split("\n")
        assert json.loads(lignes[0])["dossier"] == "entite:test"

    def test_un_dossier_mineur_n_ecrit_rien(self, tmp_path, monkeypatch):
        monkeypatch.setattr(notifications, "REPERTOIRE_FILE", tmp_path)
        resultat = notifications.notifier(
            {"dossier_id": "entite:test", "gravite": niveaux.BASSE,
             "entite": "Test", "nb_alertes": 1, "valeur_exposee_satoshi": 100,
             "adresses": [], "statut": "nouvelle"}, webhook="")
        assert resultat.ignoree_gravite is True
        assert not (tmp_path / notifications.FICHIER_FILE).exists()

    def test_un_repertoire_inaccessible_ne_fait_pas_tomber_le_criblage(
            self, tmp_path, monkeypatch):
        """Une notification perdue ne doit jamais arreter le travail utile.

        Pour rendre l'ecriture impossible de facon portable, on place un
        FICHIER la ou le code attend un repertoire : `mkdir` echoue alors sur
        tous les systemes. Un chemin absolu inexistant ne suffit pas — sous
        Windows il serait simplement cree a la racine du disque.
        """
        bloqueur = tmp_path / "bloqueur"
        bloqueur.write_text("ceci est un fichier, pas un repertoire",
                            encoding="utf-8")
        monkeypatch.setattr(notifications, "REPERTOIRE_FILE",
                            bloqueur / "sous-dossier")
        resultat = notifications.notifier(
            {"dossier_id": "x", "gravite": niveaux.CRITIQUE, "entite": "T",
             "nb_alertes": 1, "valeur_exposee_satoshi": BTC, "adresses": [],
             "statut": "nouvelle"}, webhook="")
        assert resultat.fichier is False
        assert resultat.erreurs                      # l'echec est signale

    def test_un_webhook_injoignable_ne_fait_pas_tomber_le_criblage(
            self, tmp_path, monkeypatch):
        monkeypatch.setattr(notifications, "REPERTOIRE_FILE", tmp_path)
        resultat = notifications.notifier(
            {"dossier_id": "x", "gravite": niveaux.CRITIQUE, "entite": "T",
             "nb_alertes": 1, "valeur_exposee_satoshi": BTC, "adresses": [],
             "statut": "nouvelle"},
            webhook="http://127.0.0.1:1/inexistant")
        assert resultat.fichier is True              # le canal sur ne cede pas
        assert resultat.webhook is False
        assert any("webhook" in e for e in resultat.erreurs)
