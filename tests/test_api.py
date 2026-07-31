"""Tests de la couche API.

Les routes sont des fonctions ordinaires : elles prennent une base et des
parametres, elles rendent `(code, charge)`. On les teste donc **sans lancer de
serveur**, comme n'importe quelle fonction.

L'attention porte sur la **frontiere** : ce qui entre depuis un formulaire est
une donnee non fiable. Le niveau 3 de la verification declenche un appel reseau
sortant — accepter n'importe quelle chaine reviendrait a offrir un relais.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pytest

from sanctions_radar.web import routes
from sanctions_radar.web.routes import RequeteInvalide, valider_adresse

OFAC_YAN = "12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h"
BECH32 = "bc1qeandws6k5jqxsjn7dw08pfkgnd64l4sw6uv49u"


# ==========================================================================
# La frontiere : validation de la saisie
# ==========================================================================

class TestValiderAdresse:
    def test_accepte_une_adresse_reelle(self):
        assert valider_adresse(OFAC_YAN) == OFAC_YAN
        assert valider_adresse(BECH32) == BECH32

    def test_retire_les_espaces(self):
        assert valider_adresse(f"  {OFAC_YAN}  ") == OFAC_YAN

    @pytest.mark.parametrize("saisie", ["", "   ", None])
    def test_refuse_une_saisie_vide(self, saisie):
        with pytest.raises(RequeteInvalide, match="Aucune adresse"):
            valider_adresse(saisie)

    @pytest.mark.parametrize("saisie", ["1abc", "x" * 200])
    def test_refuse_une_longueur_aberrante(self, saisie):
        with pytest.raises(RequeteInvalide, match="Longueur"):
            valider_adresse(saisie)

    @pytest.mark.parametrize("saisie", [
        "1QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h; DROP",   # tentative d'injection
        "12QtD5BFwRsdNsAZY76UVE1xy<script>alert()",  # tentative de script
        "../../../../etc/passwd/aaaaaaaaaaaaa",      # remontee de repertoire
        "12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h ' OR 1",
    ])
    def test_refuse_tout_ce_qui_n_est_pas_alphanumerique(self, saisie):
        """LE test de securite : ces chaines ne doivent jamais atteindre
        MongoDB ni declencher un appel reseau."""
        with pytest.raises(RequeteInvalide):
            valider_adresse(saisie)

    def test_refuse_une_somme_de_controle_fausse(self):
        """Une adresse mal saisie est refusee AVANT tout appel reseau."""
        with pytest.raises(RequeteInvalide, match="somme de controle"):
            valider_adresse(OFAC_YAN[:-1] + "X")


class TestBornes:
    def test_valeur_par_defaut_si_absente(self):
        assert routes._entier({}, "limite", 20, 200) == 20

    def test_valeur_par_defaut_si_illisible(self):
        assert routes._entier({"limite": ["abc"]}, "limite", 20, 200) == 20

    def test_plafonnement(self):
        """Sans plafond, `?limite=999999` sortirait 14 100 noeuds."""
        assert routes._entier({"limite": ["999999"]}, "limite", 20, 200) == 200

    def test_plancher(self):
        assert routes._entier({"limite": ["-5"]}, "limite", 20, 200) == 1

    def test_lit_une_valeur_valide(self):
        assert routes._entier({"limite": ["50"]}, "limite", 20, 200) == 50

    def test_accepte_une_chaine_nue_comme_une_liste(self):
        assert routes._entier({"limite": "50"}, "limite", 20, 200) == 50


# ==========================================================================
# Doublure de base : imite ce que pymongo expose, et rien de plus
# ==========================================================================

class FausseCollection:
    def __init__(self, documents=None):
        self.documents = list(documents or [])

    def count_documents(self, filtre=None):
        return len(self.documents)

    def find_one(self, filtre, projection=None):
        for d in self.documents:
            if all(d.get(k) == v for k, v in (filtre or {}).items()
                   if not isinstance(v, dict)):
                return dict(d)
        return None

    def find(self, filtre=None, projection=None):
        return FauxCurseur(list(self.documents))

    def aggregate(self, etapes):
        return iter([])


class FauxCurseur:
    def __init__(self, documents):
        self.documents = documents

    def sort(self, *args, **kwargs):
        return self

    def limit(self, n):
        self.documents = self.documents[:n]
        return self

    def __iter__(self):
        return iter(self.documents)


class FausseBase(dict):
    def __getitem__(self, nom):
        if nom not in self:
            self[nom] = FausseCollection()
        return super().__getitem__(nom)


@pytest.fixture
def base():
    from sanctions_radar import config
    b = FausseBase()
    b[config.COLL_CONTAMINATIONS] = FausseCollection([{
        "adresse": OFAC_YAN, "part": 1.0, "part_pourcent": 100.0,
        "valeur_contaminee_satoshi": 91_343_000_000, "saut": 3,
        "detenteur": "Xiaobing YAN", "sanctionnee": False,
        "meme_entite_que": None,
    }])
    b[config.COLL_ALERTES] = FausseCollection([{
        "txid": "abc", "gravite": "critique", "sens": "sortie de fonds",
        "valeur_exposee_satoshi": 1000, "correspondances": [],
        "detectee_a": datetime(2026, 7, 31, tzinfo=timezone.utc),
    }])
    b[config.COLL_DOSSIERS] = FausseCollection([])
    b[config.COLL_METRIQUES] = FausseCollection([{
        "debit_instantane_tx_s": 4.3, "latence_p95_recente_ms": 76.0,
        "transactions_traitees": 2801,
        "mesuree_a": datetime(2026, 7, 31, tzinfo=timezone.utc),
    }])
    b[config.COLL_TX_RETENUES] = FausseCollection([])
    b[config.COLL_SILVER_WALLETS] = FausseCollection([])
    return b


# ==========================================================================
# Les routes
# ==========================================================================

class TestRoutes:
    def test_alertes_serialise_les_dates(self, base):
        """MongoDB rend des `datetime` ; JSON ne sait pas les encoder."""
        code, charge = routes.alertes(base, {})
        assert code == 200
        assert isinstance(charge["alertes"][0]["detectee_a"], str)

    def test_alertes_refuse_une_date_illisible(self, base):
        with pytest.raises(RequeteInvalide, match="date ISO"):
            routes.alertes(base, {"depuis": ["pas-une-date"]})

    def test_metriques_serialise_les_dates(self, base):
        code, charge = routes.metriques(base, {})
        assert code == 200
        assert charge["points"] >= 0

    def test_graphe_est_borne(self, base):
        code, charge = routes.graphe(base, {"limite": ["99999"]})
        assert code == 200
        assert charge["borne"] == routes.GRAPHE_NOEUDS_MAX

    def test_graphe_expose_la_categorie_de_chaque_noeud(self, base):
        _, charge = routes.graphe(base, {})
        noeud = charge["noeuds"][0]
        assert {"adresse", "part", "valeur", "saut", "sanctionnee",
                "meme_entite_que"} <= set(noeud)

    def test_chaine_refuse_une_adresse_invalide(self, base):
        with pytest.raises(RequeteInvalide):
            routes.chaine(base, {"adresse": ["n-importe-quoi"]})

    def test_chaine_fonctionne_sans_neo4j(self, base):
        """L'interface doit rester utilisable si Neo4j est indisponible :
        seul le chemin de preuve disparait."""
        code, charge = routes.chaine(base, {"adresse": [OFAC_YAN]},
                                     session_neo4j=None)
        assert code == 200
        assert charge["chemins"] == []
        assert charge["contamination"]["part_pourcent"] == 100.0

    def test_changer_statut_refuse_un_statut_inconnu(self, base):
        with pytest.raises(RequeteInvalide, match="Statut inconnu"):
            routes.changer_statut_dossier(
                base, {"dossier": ["entite:x"], "statut": ["n-importe-quoi"]})

    def test_changer_statut_exige_un_identifiant(self, base):
        with pytest.raises(RequeteInvalide, match="Identifiant"):
            routes.changer_statut_dossier(base, {"statut": ["en_cours"]})


class TestTableDeRoutage:
    def test_toutes_les_routes_sont_declarees(self):
        attendues = {"/api/etat", "/api/verifier", "/api/chaine", "/api/dossiers",
                     "/api/alertes", "/api/metriques", "/api/graphe",
                     "/api/dossier/statut"}
        assert attendues == set(routes.ROUTES)

    def test_seule_la_chaine_a_besoin_de_neo4j(self):
        """Neo4j ne doit etre sollicite que pour le chemin de preuve : toute
        autre route qui en dependrait rendrait l'interface fragile."""
        avec_neo4j = {c for c, (_, besoin) in routes.ROUTES.items() if besoin}
        assert avec_neo4j == {"/api/chaine"}

    def test_chaque_route_est_appelable(self):
        for chemin, (fonction, _) in routes.ROUTES.items():
            assert callable(fonction), chemin
