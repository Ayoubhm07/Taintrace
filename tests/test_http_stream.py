"""Tests du lecteur HTTP : reprise sur coupure et classement des erreurs.

Aucun appel reseau : on remplace `urlopen` par un faux serveur qui coupe la
connexion la ou on le decide. C'est la seule facon de tester une reprise sans
dependre de la meteo du reseau.
"""

from __future__ import annotations

import ssl
import urllib.error

import pytest

from sanctions_radar import http_stream


class FausseReponse:
    """Imite juste ce que `iter_lines` utilise d'une reponse HTTP."""

    def __init__(self, contenu: bytes, status: int = 200,
                 couper_apres: int | None = None, headers: dict | None = None):
        self._contenu = contenu
        self._position = 0
        self._couper_apres = couper_apres
        self.status = status
        self.headers = headers or {"Accept-Ranges": "bytes"}

    def read(self, taille: int) -> bytes:
        if self._couper_apres is not None and self._position >= self._couper_apres:
            raise TimeoutError("connexion coupee")
        morceau = self._contenu[self._position:self._position + taille]
        self._position += len(morceau)
        return morceau

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False


@pytest.fixture(autouse=True)
def sans_attente(monkeypatch):
    """Neutralise les temporisations : les tests ne doivent pas dormir."""
    monkeypatch.setattr(http_stream.time, "sleep", lambda _: None)


CONTENU = b"\n".join(f"ligne-{i}".encode() for i in range(1, 21))


class TestLectureNominale:
    def test_rend_toutes_les_lignes(self, monkeypatch):
        monkeypatch.setattr(http_stream, "_open",
                            lambda url, offset: FausseReponse(CONTENU[offset:]))
        lignes = list(http_stream.iter_lines("https://exemple.test/f"))
        assert len(lignes) == 20
        assert lignes[0] == b"ligne-1"
        assert lignes[-1] == b"ligne-20"

    def test_compte_les_octets_lus(self, monkeypatch):
        monkeypatch.setattr(http_stream, "_open",
                            lambda url, offset: FausseReponse(CONTENU[offset:]))
        stats = http_stream.StreamStats()
        list(http_stream.iter_lines("https://exemple.test/f", stats))
        assert stats.bytes_read == len(CONTENU)
        assert stats.interruptions == 0


class TestRepriseSurCoupure:
    def test_une_coupure_est_rattrapee_sans_perte_ni_doublon(self, monkeypatch):
        """Le coeur du mecanisme : la ligne coupee en deux par la rupture ne
        doit etre ni perdue, ni dupliquee, ni tronquee."""
        appels = {"n": 0}

        def ouvrir(url, offset):
            appels["n"] += 1
            if appels["n"] == 1:
                # Premiere connexion : coupe au milieu du contenu.
                return FausseReponse(CONTENU, couper_apres=50)
            return FausseReponse(CONTENU[offset:], status=206)

        monkeypatch.setattr(http_stream, "_open", ouvrir)
        stats = http_stream.StreamStats()
        lignes = list(http_stream.iter_lines("https://exemple.test/f", stats))

        assert lignes == CONTENU.split(b"\n")
        assert stats.interruptions == 1
        assert appels["n"] == 2

    def test_abandonne_apres_trop_de_coupures(self, monkeypatch):
        monkeypatch.setattr(http_stream, "_open",
                            lambda url, offset: FausseReponse(CONTENU, couper_apres=0))
        monkeypatch.setattr(http_stream.config, "HTTP_MAX_RETRIES", 3)
        with pytest.raises(http_stream.DownloadFailed, match="abandon apres"):
            list(http_stream.iter_lines("https://exemple.test/f"))

    def test_refuse_de_recoller_si_le_serveur_ignore_le_range(self, monkeypatch):
        """Un serveur qui repond 200 a une requete Range renvoie tout depuis le
        debut. Recoller les deux morceaux fabriquerait une liste corrompue :
        on echoue franchement."""
        appels = {"n": 0}

        def ouvrir(url, offset):
            appels["n"] += 1
            if appels["n"] == 1:
                return FausseReponse(CONTENU, couper_apres=50)
            return FausseReponse(CONTENU, status=200)   # Range ignore

        monkeypatch.setattr(http_stream, "_open", ouvrir)
        with pytest.raises(http_stream.DownloadFailed, match="reprise impossible"):
            list(http_stream.iter_lines("https://exemple.test/f"))


class TestClassementDesErreurs:
    """Non-regression du 30/07/2026 : un certificat non verifiable avait ete
    reessaye 13 fois, soit trois minutes perdues sur une cause definitive."""

    def test_un_certificat_invalide_echoue_immediatement(self, monkeypatch):
        appels = {"n": 0}

        def ouvrir(url, offset):
            appels["n"] += 1
            raise urllib.error.URLError(
                ssl.SSLCertVerificationError(
                    1, "[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed"))

        monkeypatch.setattr(http_stream, "_open", ouvrir)
        with pytest.raises(http_stream.PermanentFailure, match="echec definitif"):
            list(http_stream.iter_lines("https://exemple.test/f"))
        assert appels["n"] == 1, "une erreur definitive ne doit pas etre reessayee"

    def test_un_404_echoue_immediatement(self, monkeypatch):
        appels = {"n": 0}

        def ouvrir(url, offset):
            appels["n"] += 1
            raise urllib.error.HTTPError(url, 404, "Not Found", {}, None)

        monkeypatch.setattr(http_stream, "_open", ouvrir)
        with pytest.raises(http_stream.PermanentFailure):
            list(http_stream.iter_lines("https://exemple.test/f"))
        assert appels["n"] == 1

    @pytest.mark.parametrize("code", [429, 500, 503])
    def test_les_codes_passagers_sont_reessayes(self, monkeypatch, code):
        appels = {"n": 0}

        def ouvrir(url, offset):
            appels["n"] += 1
            if appels["n"] < 3:
                raise urllib.error.HTTPError(url, code, "momentane", {}, None)
            return FausseReponse(CONTENU[offset:], status=206 if offset else 200)

        monkeypatch.setattr(http_stream, "_open", ouvrir)
        lignes = list(http_stream.iter_lines("https://exemple.test/f"))
        assert len(lignes) == 20
        assert appels["n"] == 3

    def test_une_coupure_reseau_reste_passagere(self, monkeypatch):
        assert http_stream._is_permanent(TimeoutError("lecture expiree")) is False


class TestContexteTls:
    def test_la_verification_reste_activee(self):
        """On corrige le magasin de racines, on ne desactive jamais le controle."""
        contexte = http_stream._SSL_CONTEXT
        assert contexte.verify_mode == ssl.CERT_REQUIRED
        assert contexte.check_hostname is True
