"""Tests du battement de coeur.

Ce qu'ils protegent : un controle de sante qui repondrait toujours « en forme »
serait pire qu'aucun controle, puisqu'on lui ferait confiance.
"""

from __future__ import annotations

import os
import time

import pytest

from sanctions_radar.streaming import heartbeat


@pytest.fixture(autouse=True)
def repertoire_temporaire(tmp_path, monkeypatch):
    """Isole chaque test dans son propre repertoire."""
    monkeypatch.setattr(heartbeat, "REPERTOIRE", tmp_path)
    heartbeat._dernier_battement.clear()
    yield tmp_path


class TestBattre:
    def test_le_premier_battement_cree_le_fichier(self):
        assert heartbeat.est_vivant("essai", 60) is False
        heartbeat.battre("essai")
        assert heartbeat.chemin("essai").exists()
        assert heartbeat.est_vivant("essai", 60) is True

    def test_l_ecriture_est_limitee_a_une_par_seconde(self, repertoire_temporaire):
        """Une boucle a 50 tours par seconde ne doit pas ecrire 50 fois la meme
        information."""
        heartbeat.battre("essai")
        premier = heartbeat.chemin("essai").read_text()
        for _ in range(50):
            heartbeat.battre("essai")
        assert heartbeat.chemin("essai").read_text() == premier

    def test_un_repertoire_inaccessible_ne_fait_pas_tomber_la_boucle(self, monkeypatch):
        """Un probleme d'ecriture du fichier de sante ne doit jamais arreter le
        criblage, qui est le travail utile."""
        monkeypatch.setattr(heartbeat, "REPERTOIRE",
                            heartbeat.Path("/chemin/qui/n/existe/pas"))
        heartbeat.battre("essai")   # ne doit lever aucune exception

    def test_deux_boucles_ont_deux_fichiers_distincts(self):
        heartbeat.battre("producteur")
        heartbeat.battre("criblage")
        assert heartbeat.chemin("producteur") != heartbeat.chemin("criblage")
        assert heartbeat.est_vivant("producteur", 60)
        assert heartbeat.est_vivant("criblage", 60)


class TestEstVivant:
    def test_faux_quand_le_fichier_n_existe_pas(self):
        """Cas du demarrage : la boucle n'a pas encore fait son premier tour."""
        assert heartbeat.est_vivant("jamais-demarre", 60) is False

    def test_faux_quand_le_battement_est_trop_ancien(self, repertoire_temporaire):
        """LE test qui compte : une boucle bloquee doit etre declaree malade."""
        heartbeat.battre("bloquee")
        fichier = heartbeat.chemin("bloquee")
        # On vieillit artificiellement le fichier de 300 secondes.
        ancien = time.time() - 300
        os.utime(fichier, (ancien, ancien))
        assert heartbeat.est_vivant("bloquee", 120) is False
        assert heartbeat.est_vivant("bloquee", 600) is True


class TestPointDEntree:
    def test_code_de_sortie_zero_quand_la_boucle_avance(self, monkeypatch):
        heartbeat.battre("essai")
        monkeypatch.setattr("sys.argv", ["heartbeat", "essai", "120"])
        assert heartbeat.main() == 0

    def test_code_de_sortie_un_quand_la_boucle_est_bloquee(self, monkeypatch):
        monkeypatch.setattr("sys.argv", ["heartbeat", "absente", "120"])
        assert heartbeat.main() == 1

    def test_arguments_manquants(self, monkeypatch):
        monkeypatch.setattr("sys.argv", ["heartbeat"])
        assert heartbeat.main() == 2
