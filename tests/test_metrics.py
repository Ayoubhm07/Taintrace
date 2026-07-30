"""Tests des metriques de flux.

Le cahier des charges exige des metriques **mesurees**. Encore faut-il que le
calcul soit juste : un p95 faux serait pire qu'une absence de metrique, parce
qu'on lui ferait confiance.
"""

from __future__ import annotations

import pytest

from sanctions_radar.streaming.metrics import Compteurs, centile


class TestCentile:
    def test_sur_une_serie_connue(self):
        # 1..100 : le 95e centile vaut 95,05 par interpolation lineaire.
        valeurs = [float(n) for n in range(1, 101)]
        assert centile(valeurs, 0.95) == pytest.approx(95.05, abs=0.01)
        assert centile(valeurs, 0.50) == pytest.approx(50.5, abs=0.01)

    def test_ne_depend_pas_de_l_ordre_d_entree(self):
        croissant = [1.0, 2.0, 3.0, 4.0, 5.0]
        melange = [3.0, 1.0, 5.0, 2.0, 4.0]
        assert centile(croissant, 0.75) == centile(melange, 0.75)

    def test_une_seule_valeur(self):
        assert centile([42.0], 0.95) == 42.0

    def test_liste_vide_renvoie_zero_sans_lever(self):
        """Une metrique absente ne doit pas faire tomber le consommateur."""
        assert centile([], 0.95) == 0.0

    def test_les_bornes(self):
        valeurs = [10.0, 20.0, 30.0]
        assert centile(valeurs, 0.0) == 10.0
        assert centile(valeurs, 1.0) == 30.0

    def test_le_p95_reflete_les_a_coups_que_la_moyenne_cache(self):
        """99 transactions rapides et une tres lente : la moyenne ment,
        le p95 aussi mais moins, le max dit la verite."""
        valeurs = [0.001] * 99 + [10.0]
        moyenne = sum(valeurs) / len(valeurs)
        assert moyenne == pytest.approx(0.101, abs=0.001)
        assert centile(valeurs, 0.95) == pytest.approx(0.001, abs=0.001)
        assert max(valeurs) == 10.0


class TestCompteurs:
    def test_compte_les_transactions_et_les_alertes(self):
        c = Compteurs()
        c.enregistrer(0.01, a_declenche_alerte=False)
        c.enregistrer(0.02, a_declenche_alerte=True)
        c.enregistrer(0.03, a_declenche_alerte=True)
        instantane = c.instantane()
        assert instantane["transactions_traitees"] == 3
        assert instantane["alertes_emises"] == 2

    def test_la_fenetre_de_latence_est_bornee(self):
        """Sans borne, un consommateur qui tourne une semaine accumulerait des
        millions de mesures en memoire pour calculer un centile."""
        c = Compteurs(fenetre=100)
        for i in range(1000):
            c.enregistrer(i / 1000, a_declenche_alerte=False)
        assert len(c.latences_s) == 100
        # Le compteur global, lui, n'est pas borne.
        assert c.instantane()["transactions_traitees"] == 1000

    def test_les_latences_sont_exprimees_en_millisecondes(self):
        c = Compteurs()
        c.enregistrer(0.250, a_declenche_alerte=False)
        assert c.instantane()["latence_mediane_ms"] == pytest.approx(250.0, abs=0.1)

    def test_le_debit_instantane_se_reinitialise_a_chaque_lecture(self):
        c = Compteurs()
        for _ in range(10):
            c.enregistrer(0.01, a_declenche_alerte=False)
        c.debit_instantane_tx_s()          # premiere lecture : consomme les 10
        assert c.debit_instantane_tx_s() == 0.0   # plus rien depuis

    def test_l_instantane_est_serialisable_pour_mongo(self):
        import json
        c = Compteurs()
        c.enregistrer(0.05, a_declenche_alerte=True)
        # Doit passer tel quel dans un document : que des types simples.
        json.dumps(c.instantane())

    def test_resume_lisible_sans_aucune_transaction(self):
        """Cas du demarrage : rien n'est encore passe, ca ne doit pas planter."""
        assert "0 tx" in Compteurs().resume_lisible()

    def test_deux_fenetres_de_latence_repondent_a_deux_questions(self):
        """Non-regression, constat du 30/07/2026 en conditions reelles.

        Apres une panne de 90 s, le consommateur rattrape son retard : les
        messages en attente affichent 80 a 120 s de latence, ce qui est exact.
        Mais ces valeurs polluent le p95 pendant seize minutes alors que le
        systeme traite en 57 ms. Il faut donc les deux chiffres.
        """
        import time as _time

        c = Compteurs(fenetre_recente_s=1)
        # Le rattrapage : des latences enormes, reellement subies.
        for _ in range(100):
            c.enregistrer(90.0, a_declenche_alerte=False)
        _time.sleep(1.1)   # ces mesures sortent de la fenetre « recente »
        # Le regime etabli qui suit.
        for _ in range(100):
            c.enregistrer(0.05, a_declenche_alerte=False)

        m = c.instantane()
        # La fenetre longue garde la trace de l'incident : c'est son role.
        assert m["latence_p95_ms"] > 50_000
        # La fenetre courte montre l'etat courant.
        assert m["latence_p95_recente_ms"] < 100
        assert m["echantillon_recent"] == 100
        assert m["echantillon_latence"] == 200

    def test_le_resume_affiche_la_latence_courante(self):
        c = Compteurs()
        c.enregistrer(0.05, a_declenche_alerte=False)
        photo = c.instantane()
        assert f"sur {photo['fenetre_recente_s']} s" in c.resume_lisible(photo)

    def test_le_resume_reutilise_la_photographie_fournie(self):
        """Non-regression, bug observe le 30/07/2026 en conditions reelles.

        Le journal affichait « 0.0 tx/s » alors que 38 transactions venaient
        d'etre criblees : le code prenait une photographie pour la base, puis
        appelait `resume_lisible()` qui en declenchait une seconde. La premiere
        ayant deja consomme la fenetre, la seconde ne voyait plus rien.
        """
        import time as _time

        c = Compteurs()
        for _ in range(50):
            c.enregistrer(0.01, a_declenche_alerte=False)
        # Sous Windows, `time.monotonic()` avance par pas d'environ 15 ms.
        # Sans cette pause, 50 iterations tiennent dans un seul tic : l'ecart
        # mesure vaut exactement zero et le debit est indefini.
        _time.sleep(0.05)

        photo = c.instantane()
        assert photo["debit_instantane_tx_s"] > 0

        # Le resume doit refleter la photographie, pas en refabriquer une.
        assert f"{photo['debit_instantane_tx_s']} tx/s" in c.resume_lisible(photo)
        # Contre-epreuve : sans la photographie, on retombe bien a zero.
        assert "0.0 tx/s" in c.resume_lisible()
