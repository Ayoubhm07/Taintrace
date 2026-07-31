"""Serveur HTTP de l'interface — bibliotheque standard uniquement.

POURQUOI PAS DE CADRICIEL WEB
------------------------------
Le test impose par le cahier des charges : *qu'est-ce qui devient impossible
sans cette bibliotheque ?* Pour huit routes en lecture seule et un flux
d'evenements, la reponse est : **rien**. `ThreadingHTTPServer` de la
bibliotheque standard sert exactement le meme role.

Ce que ce choix coute : environ 150 lignes de colle ecrites a la main.
Ce qu'il evite : une dependance, une image plus lourde, et une brique de plus
a justifier devant un jury.

Ce module ne contient **aucune logique metier**. Il traduit du HTTP en appels
de fonctions et retraduit les resultats. Tout le sens vit dans `routes.py`, qui
se teste sans serveur.

LE FLUX D'ALERTES
-----------------
`/api/flux` est un flux d'evenements serveur (Server-Sent Events) : une
connexion HTTP maintenue ouverte, sur laquelle le serveur pousse les nouvelles
alertes. Choisi contre le WebSocket parce qu'il va dans un seul sens — du
serveur vers le navigateur — ce qui est exactement le besoin, et qu'il tient en
dix lignes sans aucune bibliotheque.
"""

from __future__ import annotations

import json
import logging
import mimetypes
import os
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from .. import config, store
from ..streaming import alerts as module_alertes
from . import routes

log = logging.getLogger(__name__)

RACINE_STATIQUE = Path(os.getenv("WEB_RACINE", "/app/web"))
PORT = int(os.getenv("WEB_PORT", "8090"))
ADRESSE_ECOUTE = os.getenv("WEB_HOTE", "0.0.0.0")

# Cadence d'interrogation du flux d'alertes. Deux secondes : assez pour donner
# l'impression du direct, assez peu pour ne pas marteler MongoDB.
FLUX_PERIODE_S = 2.0
FLUX_BATTEMENT_S = 20.0


class EncodeurJSON(json.JSONEncoder):
    """Les dates de MongoDB ne sont pas serialisables telles quelles."""

    def default(self, o):
        if isinstance(o, datetime):
            return o.isoformat()
        return super().default(o)


class Gestionnaire(BaseHTTPRequestHandler):
    """Traduit HTTP en appels de fonctions. Aucune logique metier ici."""

    protocol_version = "HTTP/1.1"
    server_version = "sanctions-radar"
    sys_version = ""

    # --- Journalisation ---------------------------------------------------
    def log_message(self, format, *args):  # noqa: A002
        # Le journal par defaut ecrit sur stderr sans niveau : illisible dans
        # les journaux Docker melanges au reste.
        log.debug("%s - %s", self.address_string(), format % args)

    # --- Reponses ---------------------------------------------------------
    def _entetes_communs(self) -> None:
        # L'interface ne charge rien depuis le reseau. On l'impose par en-tete
        # plutot que de l'esperer : une politique de securite du contenu qui
        # interdit toute origine externe rend la promesse verifiable.
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; font-src 'self'; "
            "frame-ancestors 'none'; base-uri 'none'")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")

    def _json(self, code: int, charge: dict) -> None:
        corps = json.dumps(charge, cls=EncodeurJSON, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(corps)))
        self.send_header("Cache-Control", "no-store")
        self._entetes_communs()
        self.end_headers()
        self.wfile.write(corps)

    def _erreur(self, code: int, message: str) -> None:
        self._json(code, {"erreur": message})

    # --- Routage ----------------------------------------------------------
    def do_GET(self):  # noqa: N802
        chemin = urlparse(self.path)
        try:
            if chemin.path == "/api/flux":
                return self._flux()
            if chemin.path.startswith("/api/"):
                return self._api(chemin.path, parse_qs(chemin.query))
            return self._statique(chemin.path)
        except BrokenPipeError:
            # Le navigateur a ferme l'onglet pendant l'envoi. Sans consequence.
            pass
        except Exception as exc:  # noqa: BLE001
            log.exception("erreur non prevue sur %s", self.path)
            try:
                self._erreur(500, f"Erreur interne : {type(exc).__name__}")
            except Exception:  # noqa: BLE001
                pass

    def _api(self, chemin: str, params: dict) -> None:
        entree = routes.ROUTES.get(chemin)
        if entree is None:
            return self._erreur(404, f"Route inconnue : {chemin}")

        fonction, besoin_neo4j = entree
        base = self.server.base_mongo
        debut = time.perf_counter()
        try:
            if besoin_neo4j:
                session = self.server.session_neo4j()
                try:
                    code, charge = fonction(base, params, session)
                finally:
                    if session is not None:
                        session.close()
            else:
                code, charge = fonction(base, params)
        except routes.RequeteInvalide as invalide:
            # Saisie refusee : le message est destine a l'utilisateur.
            return self._erreur(400, str(invalide))
        except Exception as exc:  # noqa: BLE001
            log.exception("route %s en echec", chemin)
            return self._erreur(500, f"Erreur interne : {type(exc).__name__}")

        if isinstance(charge, dict):
            charge["_duree_ms"] = round((time.perf_counter() - debut) * 1000, 2)
        self._json(code, charge)

    # --- Flux d'evenements ------------------------------------------------
    def _flux(self) -> None:
        """Pousse les nouvelles alertes vers le navigateur, sans rechargement."""
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self._entetes_communs()
        self.end_headers()

        base = self.server.base_mongo
        depuis = datetime.now(timezone.utc)
        dernier_battement = time.monotonic()

        try:
            while not self.server.arret.is_set():
                nouvelles = list(base[config.COLL_ALERTES]
                                 .find({"detectee_a": {"$gt": depuis}}, {"_id": 0})
                                 .sort("detectee_a", 1).limit(20))
                for alerte in nouvelles:
                    depuis = max(depuis, alerte["detectee_a"])
                    self._evenement("alerte", alerte)

                if nouvelles:
                    self._evenement("dossiers", {
                        "ouverts": base[config.COLL_DOSSIERS].count_documents(
                            {"statut": {"$ne": module_alertes.CLASSEE}})})

                maintenant = time.monotonic()
                if maintenant - dernier_battement >= FLUX_BATTEMENT_S:
                    # Commentaire SSE : maintient la connexion ouverte a travers
                    # les mandataires qui coupent les flux silencieux.
                    self.wfile.write(b": battement\n\n")
                    self.wfile.flush()
                    dernier_battement = maintenant

                time.sleep(FLUX_PERIODE_S)
        except (BrokenPipeError, ConnectionResetError):
            pass   # onglet ferme

    def _evenement(self, nom: str, charge: dict) -> None:
        corps = json.dumps(charge, cls=EncodeurJSON, ensure_ascii=False)
        self.wfile.write(f"event: {nom}\ndata: {corps}\n\n".encode("utf-8"))
        self.wfile.flush()

    # --- Fichiers statiques -----------------------------------------------
    def _statique(self, chemin: str) -> None:
        relatif = unquote(chemin).lstrip("/") or "index.html"
        cible = (RACINE_STATIQUE / relatif).resolve()

        # Protection contre la remontee de repertoire (`../../etc/passwd`).
        # `resolve()` normalise, la comparaison verifie qu'on reste dedans.
        try:
            cible.relative_to(RACINE_STATIQUE.resolve())
        except ValueError:
            return self._erreur(403, "Chemin refuse.")

        if not cible.is_file():
            return self._erreur(404, "Fichier introuvable.")

        type_mime, _ = mimetypes.guess_type(str(cible))
        corps = cible.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", type_mime or "application/octet-stream")
        self.send_header("Content-Length", str(len(corps)))
        # Les fichiers de l'interface changent a chaque deploiement local :
        # pas de cache long, sinon on debogue une version fantome.
        self.send_header("Cache-Control",
                         "public, max-age=31536000, immutable"
                         if "/vendor/" in chemin else "no-cache")
        self._entetes_communs()
        self.end_headers()
        self.wfile.write(corps)


class Serveur(ThreadingHTTPServer):
    """Serveur multifil : le flux d'evenements occupe un fil par navigateur."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(self, adresse, gestionnaire):
        super().__init__(adresse, gestionnaire)
        self.arret = threading.Event()
        self.client_mongo = store.connect()
        self.base_mongo = self.client_mongo[config.MONGO_DB]
        self._pilote_neo4j = None

    def session_neo4j(self):
        """Ouvre une session Neo4j, ou None si le service est indisponible.

        L'interface doit rester utilisable sans Neo4j : seul le chemin de
        preuve disparait, la verification et les alertes continuent.
        """
        try:
            if self._pilote_neo4j is None:
                from ..graphe import neo4j_store
                self._pilote_neo4j = neo4j_store.pilote()
            return self._pilote_neo4j.session()
        except Exception as exc:  # noqa: BLE001
            log.warning("Neo4j indisponible : %s", exc)
            return None

    def fermer(self):
        self.arret.set()
        if self._pilote_neo4j is not None:
            self._pilote_neo4j.close()
        self.client_mongo.close()


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s | %(message)s")

    serveur = Serveur((ADRESSE_ECOUTE, PORT), Gestionnaire)

    def _arret(signum, _frame):
        log.info("signal %s recu, arret de l'interface", signum)
        serveur.fermer()
        serveur.shutdown()
        sys.exit(0)

    signal.signal(signal.SIGTERM, _arret)
    signal.signal(signal.SIGINT, _arret)

    log.info("interface disponible sur http://localhost:%d (racine %s)",
             PORT, RACINE_STATIQUE)
    try:
        serveur.serve_forever()
    finally:
        serveur.fermer()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
