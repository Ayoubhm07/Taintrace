"""Lecture HTTP en flux, avec reprise apres coupure.

POURQUOI CE MODULE EXISTE
-------------------------
Mesure du 29/07/2026, depuis la machine cible : le telechargement du flux
OpenSanctions (350,3 Mo) a decroche une fois, a 252,7 Mo, sur un
`TimeoutError` de lecture. Sans reprise, le DAG aurait echoue apres avoir
consomme 4 minutes de reseau — et il aurait recommence a zero au retry suivant.

La parade est le mecanisme standard du protocole HTTP : l'en-tete `Range`.
On memorise le nombre d'octets deja lus, et on redemande la suite. Le serveur
d'OpenSanctions repond bien `206 Partial Content` (verifie).

CE QU'ON NE FAIT PAS
--------------------
On n'ecrit jamais le fichier sur disque. La machine a 13 Go libres ; poser
350 Mo par jour dans un volume Docker serait absurde alors qu'on ne garde au
final que ~2 700 adresses, soit moins de 1 Mo. On lit, on filtre, on oublie.
"""

from __future__ import annotations

import socket
import ssl
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from dataclasses import dataclass

from . import config


class DownloadFailed(RuntimeError):
    """Le flux n'a pas pu etre lu jusqu'au bout malgre les reprises."""


class PermanentFailure(DownloadFailed):
    """Erreur qu'aucun reessai ne reparera : on echoue tout de suite.

    Constat du 30/07/2026 : un certificat non verifiable a ete reessaye
    13 fois avec attente croissante, soit trois minutes perdues, avant de
    signaler une erreur qui etait definitive des la premiere tentative. Pire,
    l'attente noyait la vraie cause sous une pile d'appels.
    """


# --------------------------------------------------------------------------
# Confiance TLS
# --------------------------------------------------------------------------

def _ssl_context() -> ssl.SSLContext:
    """Contexte TLS s'appuyant sur le magasin de racines de Mozilla.

    POURQUOI NE PAS UTILISER LE MAGASIN DU SYSTEME
    ----------------------------------------------
    Constat du 30/07/2026. Le certificat de `treasury.gov` se rattache a la
    chaine suivante :

        ofac.treas.gov
          <- Entrust OV TLS Issuing RSA CA 2
            <- Sectigo Public Server Authentication Root R46

    Cette racine Sectigo est recente : Windows la recoit par mise a jour
    automatique, mais l'image Debian d'Airflow embarque un instantane fige de
    140 racines qui ne la contient pas. Resultat : le telechargement marchait
    sur la machine et echouait dans le conteneur.

    `certifi` distribue le magasin de Mozilla, mis a jour a chaque version du
    paquet. On y gagne une confiance **explicite et versionnee** au lieu de
    dependre de l'age de l'image de base. La verification reste entiere : on ne
    desactive rien.
    """
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except ImportError:
        # Repli sur le magasin du systeme. Fonctionne sur la machine de
        # developpement ; peut echouer dans un conteneur ancien.
        return ssl.create_default_context()


_SSL_CONTEXT = _ssl_context()

# Codes HTTP qui meritent un reessai : le serveur est momentanement indisponible
# ou nous demande d'attendre. Tous les autres codes 4xx sont definitifs.
_RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})


def _is_permanent(exc: Exception) -> bool:
    """Distingue une panne passagere d'une erreur qui ne guerira jamais."""
    if isinstance(exc, urllib.error.HTTPError):
        return exc.code not in _RETRYABLE_STATUS
    # Un certificat non verifiable le restera : le reessayer ne change rien
    # au magasin de confiance ni a la chaine envoyee par le serveur.
    cause = getattr(exc, "reason", None)
    return isinstance(exc, ssl.SSLCertVerificationError) or isinstance(
        cause, ssl.SSLCertVerificationError)


@dataclass
class StreamStats:
    """Ce que la lecture a coute. Renvoye a l'appelant pour les journaux."""

    bytes_read: int = 0
    interruptions: int = 0
    duration_s: float = 0.0
    resume_supported: bool = False


def _open(url: str, offset: int):
    headers = {
        "User-Agent": config.USER_AGENT,
        # On refuse la compression : elle empeche de raisonner en octets bruts,
        # donc de reprendre proprement a la bonne position.
        "Accept-Encoding": "identity",
    }
    if offset:
        headers["Range"] = f"bytes={offset}-"
    request = urllib.request.Request(url, headers=headers)
    return urllib.request.urlopen(request, timeout=config.HTTP_READ_TIMEOUT_S,
                                  context=_SSL_CONTEXT)


def iter_lines(url: str, stats: StreamStats | None = None) -> Iterator[bytes]:
    """Parcourt un document distant ligne par ligne, en survivant aux coupures.

    Rend les lignes sans le saut de ligne final. Le tampon `tail` conserve la
    ligne coupee en deux par une frontiere de bloc — ou par une coupure reseau,
    ce qui est exactement le cas qu'on veut ne pas corrompre.

    Leve `DownloadFailed` si le nombre de reprises depasse la limite : mieux
    vaut un DAG en echec visible qu'une liste de sanctions silencieusement
    tronquee.
    """
    stats = stats if stats is not None else StreamStats()
    started = time.monotonic()
    offset = 0
    tail = b""
    attempts = 0

    while True:
        try:
            with _open(url, offset) as response:
                if offset == 0:
                    stats.resume_supported = (
                        response.headers.get("Accept-Ranges", "").lower() == "bytes"
                    )
                elif response.status == 206:
                    stats.resume_supported = True
                elif response.status == 200:
                    # Le serveur a ignore le Range et renvoie tout depuis le
                    # debut : on ne peut pas recoller les morceaux sans doublons.
                    raise DownloadFailed(
                        f"{url} : reprise impossible, le serveur a renvoye 200 "
                        f"au lieu de 206 apres {offset} octets."
                    )

                while True:
                    chunk = response.read(config.HTTP_CHUNK_BYTES)
                    if not chunk:
                        if tail:
                            yield tail
                            tail = b""
                        stats.bytes_read = offset
                        stats.duration_s = time.monotonic() - started
                        return
                    offset += len(chunk)
                    buffer = tail + chunk
                    *lines, tail = buffer.split(b"\n")
                    yield from lines

        except DownloadFailed:
            raise
        except (urllib.error.URLError, TimeoutError, OSError, socket.error) as exc:
            if _is_permanent(exc):
                # Inutile d'attendre : la cause ne changera pas d'elle-meme.
                # On remonte le message d'origine, lisible tel quel dans les
                # journaux d'Airflow.
                raise PermanentFailure(
                    f"{url} : echec definitif apres {offset} octets. {exc}"
                ) from exc
            attempts += 1
            stats.interruptions = attempts
            if attempts > config.HTTP_MAX_RETRIES:
                raise DownloadFailed(
                    f"{url} : abandon apres {attempts} coupures, "
                    f"{offset} octets lus. Derniere erreur : {exc!r}"
                ) from exc
            # Attente exponentielle plafonnee : on laisse au reseau le temps de
            # revenir sans transformer le DAG en boucle d'attente infinie.
            time.sleep(min(2 ** attempts, 20))


def fetch_bytes(url: str, stats: StreamStats | None = None) -> bytes:
    """Recupere un document entier en memoire, avec la meme reprise.

    Reserve aux petits documents. Le CSV d'OFAC pese 5,6 Mo mesures : le charger
    d'un bloc est plus simple et plus sur que de le traiter en flux, parce que
    ses champs de texte libre contiennent des retours a la ligne echappes que
    seul un parseur CSV complet sait interpreter.
    """
    return b"\n".join(iter_lines(url, stats))
