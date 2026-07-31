"""Les routes de l'API, ecrites comme des fonctions ordinaires.

POURQUOI ELLES NE CONNAISSENT PAS HTTP
---------------------------------------
Chaque route prend une base de donnees et un dictionnaire de parametres, et
rend un couple `(code, charge utile)`. Elle ne sait rien des en-tetes, des
sockets ni du serveur. Consequence directe : **elles se testent sans lancer de
serveur**, comme n'importe quelle fonction — ce qui est la seule facon d'avoir
une couverture honnete sur une API.

La colle HTTP vit dans `serveur.py` et ne contient aucune logique metier.

LA VALIDATION SE FAIT ICI, PAS AILLEURS
----------------------------------------
Une adresse arrive d'un formulaire : c'est une donnee non fiable. On la valide
au premier contact — format, longueur, somme de controle — avant de la laisser
atteindre MongoDB ou, pire, declencher un appel reseau sortant. Le niveau 3 de
la verification interroge une API publique : accepter n'importe quelle chaine
reviendrait a offrir un relais a qui voudrait s'en servir.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone

from .. import chains, config, store
from ..graphe import verification
from ..streaming import alerts as module_alertes

log = logging.getLogger(__name__)

# Bornes de saisie. Une adresse Bitcoin fait entre 26 et 62 caracteres ; au-dela
# c'est du bruit ou une tentative, et on refuse avant tout traitement.
ADRESSE_MIN = 20
ADRESSE_MAX = 100

# Plafonds sur les listes rendues. Sans eux, `?limite=999999` ferait sortir
# 14 100 noeuds vers un navigateur qui n'en affichera jamais autant.
LIMITE_DEFAUT = 20
LIMITE_MAX = 200
GRAPHE_NOEUDS_MAX = 200


class RequeteInvalide(ValueError):
    """Saisie refusee. Le message est destine a l'utilisateur, pas aux journaux."""


def _entier(params: dict, cle: str, defaut: int, maximum: int) -> int:
    """Lit un entier de la requete en le bornant. Ne leve jamais sur du texte."""
    brut = (params.get(cle) or [""])[0] if isinstance(params.get(cle), list) \
        else params.get(cle)
    try:
        valeur = int(brut)
    except (TypeError, ValueError):
        return defaut
    return max(1, min(valeur, maximum))


def _texte(params: dict, cle: str) -> str:
    brut = params.get(cle)
    if isinstance(brut, list):
        brut = brut[0] if brut else ""
    return (brut or "").strip()


def valider_adresse(brute: str) -> str:
    """Verifie qu'une saisie ressemble a une adresse avant tout traitement.

    On ne verifie pas seulement la longueur : `detect_chain` controle la somme
    de controle. Une adresse mal saisie est donc refusee **avant** de declencher
    un appel reseau — c'est une protection, pas un confort.
    """
    adresse = (brute or "").strip()
    if not adresse:
        raise RequeteInvalide("Aucune adresse fournie.")
    if not ADRESSE_MIN <= len(adresse) <= ADRESSE_MAX:
        raise RequeteInvalide(
            f"Longueur invalide ({len(adresse)} caracteres). "
            f"Une adresse Bitcoin en compte entre 26 et 62.")
    if not adresse.isalnum():
        raise RequeteInvalide(
            "L'adresse ne doit contenir que des lettres et des chiffres.")
    if chains.detect_chain(adresse) is None:
        raise RequeteInvalide(
            "Cette chaine n'est pas une adresse valide : la somme de controle "
            "ne correspond pas. Verifiez la saisie.")
    return adresse


# --------------------------------------------------------------------------
# Routes
# --------------------------------------------------------------------------

def etat(database, params: dict) -> tuple[int, dict]:
    """Chiffres du bandeau superieur. Tout vient de la base, rien n'est fige."""
    resume = store.summarise(database)
    dernier = list(database[config.COLL_METRIQUES]
                   .find({}, {"_id": 0}).sort("mesuree_a", -1).limit(1))
    metriques = dernier[0] if dernier else {}
    return 200, {
        "portefeuilles": resume.get("total_wallets", 0),
        "btc_surveillees": resume.get("by_chain", {}).get("BTC", 0),
        "contaminations": database[config.COLL_CONTAMINATIONS].count_documents({}),
        "alertes": database[config.COLL_ALERTES].count_documents({}),
        "dossiers_ouverts": database[config.COLL_DOSSIERS].count_documents(
            {"statut": {"$ne": module_alertes.CLASSEE}}),
        "debit_tx_s": metriques.get("debit_instantane_tx_s", 0),
        "latence_p95_ms": metriques.get("latence_p95_recente_ms", 0),
        "transactions_criblees": metriques.get("transactions_traitees", 0),
        "mesuree_a": metriques.get("mesuree_a"),
    }


def verifier(database, params: dict) -> tuple[int, dict]:
    """LE point d'entree du produit : une adresse entre, un verdict sort."""
    adresse = valider_adresse(_texte(params, "adresse"))
    # `directe=0` limite aux niveaux 1 et 2 : reponse en quelques millisecondes,
    # sans appel reseau. C'est le mode qu'un site marchand utiliserait.
    directe = _texte(params, "directe") != "0"
    verdict = verification.verifier(database, adresse, verification_directe=directe)
    return 200, verdict.as_dict()


def chaine(database, params: dict, session_neo4j=None) -> tuple[int, dict]:
    """Le chemin de l'argent entre une entite sanctionnee et cette adresse.

    C'est la piece a conviction : non pas « contamine a 25 % », mais « voici
    par ou l'argent est passe, avec les liens blockchain ».
    """
    adresse = valider_adresse(_texte(params, "adresse"))
    sauts = _entier(params, "sauts", 6, 10)

    contamination = database[config.COLL_CONTAMINATIONS].find_one(
        {"adresse": adresse}, {"_id": 0})

    chemins: list = []
    if session_neo4j is not None:
        from ..graphe import neo4j_store
        try:
            chemins = neo4j_store.chaine_vers(session_neo4j, adresse, sauts)
        except Exception as exc:  # noqa: BLE001
            # Neo4j indisponible ne doit pas faire echouer la page : la
            # contamination reste lisible sans le chemin.
            log.warning("chemin indisponible pour %s : %s", adresse, exc)

    return 200, {
        "adresse": adresse,
        "contamination": contamination,
        "chemins": chemins,
        "nombre_chemins": len(chemins),
    }


def dossiers(database, params: dict) -> tuple[int, dict]:
    """La file de travail : ce sur quoi un analyste ouvre sa journee.

    `tous=1` ramene aussi les dossiers classes. Sans cela, un dossier ferme
    devenait invisible pour toujours — et un outil de conformite doit pouvoir
    montrer ce qu'il a clos.
    """
    limite = _entier(params, "limite", LIMITE_DEFAUT, LIMITE_MAX)
    tous = _texte(params, "tous") == "1"
    ouverts = module_alertes.file_de_travail(database, limite,
                                             inclure_classes=tous)
    for dossier in ouverts:
        for cle in ("ouvert_a", "derniere_alerte_a", "modifie_a", "classee_a"):
            if isinstance(dossier.get(cle), datetime):
                dossier[cle] = dossier[cle].isoformat()
    total = database[config.COLL_DOSSIERS].count_documents({})
    ouverts_total = database[config.COLL_DOSSIERS].count_documents(
        {"statut": {"$ne": module_alertes.CLASSEE}})
    return 200, {
        "dossiers": ouverts,
        "total_ouverts": ouverts_total,
        "total_classes": total - ouverts_total,
        "total": total,
        "inclut_classes": tous,
    }


def alertes(database, params: dict) -> tuple[int, dict]:
    """Alertes recentes, une par transaction."""
    limite = _entier(params, "limite", LIMITE_DEFAUT, LIMITE_MAX)
    depuis = _texte(params, "depuis")

    filtre: dict = {}
    if depuis:
        try:
            filtre["detectee_a"] = {"$gt": datetime.fromisoformat(depuis)}
        except ValueError:
            raise RequeteInvalide("Le parametre `depuis` doit etre une date ISO.")

    lignes = list(database[config.COLL_ALERTES].find(filtre, {"_id": 0})
                  .sort("detectee_a", -1).limit(limite))
    for ligne in lignes:
        if isinstance(ligne.get("detectee_a"), datetime):
            ligne["detectee_a"] = ligne["detectee_a"].isoformat()
    return 200, {"alertes": lignes,
                 "total": database[config.COLL_ALERTES].count_documents({})}


def metriques(database, params: dict) -> tuple[int, dict]:
    """Serie recente des metriques, pour tracer une courbe."""
    limite = _entier(params, "limite", 60, 240)
    depuis = datetime.now(timezone.utc) - timedelta(hours=6)
    serie = list(database[config.COLL_METRIQUES]
                 .find({"mesuree_a": {"$gte": depuis}}, {"_id": 0})
                 .sort("mesuree_a", -1).limit(limite))
    for point in serie:
        if isinstance(point.get("mesuree_a"), datetime):
            point["mesuree_a"] = point["mesuree_a"].isoformat()
    serie.reverse()   # du plus ancien au plus recent, pour l'affichage
    return 200, {"serie": serie, "points": len(serie)}


def graphe(database, params: dict) -> tuple[int, dict]:
    """Noeuds et aretes pour la visualisation, bornes a 200 noeuds.

    Le graphe complet compte 14 100 adresses. En envoyer ne serait-ce que le
    dixieme produirait une galette illisible, quelle que soit la qualite du
    rendu. On selectionne donc les plus contaminees **par valeur** — celles
    qu'un analyste regarde.
    """
    limite = _entier(params, "limite", 120, GRAPHE_NOEUDS_MAX)

    contaminations = list(database[config.COLL_CONTAMINATIONS]
                          .find({}, {"_id": 0})
                          .sort("valeur_contaminee_satoshi", -1).limit(limite))
    retenues = {c["adresse"] for c in contaminations}

    noeuds = [{
        "adresse": c["adresse"],
        "part": c.get("part", 0.0),
        "valeur": c.get("valeur_contaminee_satoshi", 0),
        "saut": c.get("saut", 0),
        "detenteur": c.get("detenteur"),
        "sanctionnee": bool(c.get("sanctionnee")),
        "meme_entite_que": c.get("meme_entite_que"),
    } for c in contaminations]

    # Aretes reconstituees depuis les transactions retenues : on ne garde que
    # celles dont les deux extremites sont dans l'echantillon.
    aretes = []
    for tx in database[config.COLL_TX_RETENUES].find({}, {"_id": 0}):
        sources = [e["adresse"] for e in tx.get("entrees", [])
                   if e["adresse"] in retenues]
        cibles = [s["adresse"] for s in tx.get("sorties", [])
                  if s["adresse"] in retenues]
        for source in sources:
            for cible in cibles:
                if source != cible:
                    aretes.append({"de": source, "vers": cible,
                                   "txid": tx["txid"]})

    return 200, {"noeuds": noeuds, "aretes": aretes,
                 "total_contaminations":
                     database[config.COLL_CONTAMINATIONS].count_documents({}),
                 "borne": limite}


def changer_statut_dossier(database, params: dict) -> tuple[int, dict]:
    """Fait avancer un dossier dans son cycle de vie."""
    dossier_id = _texte(params, "dossier")
    statut = _texte(params, "statut")
    if not dossier_id:
        raise RequeteInvalide("Identifiant de dossier manquant.")
    if statut not in module_alertes.CYCLE_DE_VIE:
        raise RequeteInvalide(
            f"Statut inconnu. Attendu : {', '.join(module_alertes.CYCLE_DE_VIE)}.")

    trouve = module_alertes.changer_statut(
        database, dossier_id, statut,
        par=_texte(params, "par") or "interface",
        commentaire=_texte(params, "commentaire"))
    if not trouve:
        return 404, {"erreur": f"Dossier introuvable : {dossier_id}"}
    return 200, {"dossier": dossier_id, "statut": statut}


# Table de routage. Les fonctions marquees `neo4j` recoivent une session.
ROUTES = {
    "/api/etat": (etat, False),
    "/api/verifier": (verifier, False),
    "/api/chaine": (chaine, True),
    "/api/dossiers": (dossiers, False),
    "/api/alertes": (alertes, False),
    "/api/metriques": (metriques, False),
    "/api/graphe": (graphe, False),
    "/api/dossier/statut": (changer_statut_dossier, False),
}
