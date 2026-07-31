"""Demonstration de la propagation de contamination.

    python scripts/demo_phase3.py                  # construit puis montre
    python scripts/demo_phase3.py --etat           # montre sans reconstruire
    python scripts/demo_phase3.py --sauts 4        # profondeur parametrable
    python scripts/demo_phase3.py --sans-neo4j     # calcul seul, sans graphe

CE QUE CETTE DEMONSTRATION MONTRE
----------------------------------
Une entite sanctionnee envoie des fonds. Le beneficiaire les melange, les
reverse. Trois mains plus loin, quelqu'un recoit de l'argent dont une part vient
d'une adresse gelee par le Tresor americain — sans avoir jamais entendu parler
de cette entite.

C'est le probleme que le projet resout, et il n'existe pas de raccourci : sans
graphe et sans regle de propagation, ce beneficiaire indirect est invisible.
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sanctions_radar import config, store               # noqa: E402
from sanctions_radar.graphe import neo4j_store, pipeline  # noqa: E402

SEPARATEUR = "=" * 76


def titre(texte: str) -> None:
    print(f"\n{SEPARATEUR}\n{texte}\n{SEPARATEUR}")


def btc(satoshis: int) -> str:
    """Convertit des satoshis en bitcoins. Un satoshi = un cent-millionieme."""
    return f"{satoshis / 1e8:.8f} BTC"


def construire(database, options) -> dict:
    titre("CONSTRUCTION DU GRAPHE")
    print("  On part des adresses sanctionnees, on suit l'argent sur "
          f"{options.sauts} sauts.")
    print("  L'exploration poursuit d'abord les branches qui portent le plus")
    print("  de valeur contaminee — c'est l'ordre dans lequel un enqueteur")
    print("  travaille, et c'est ce qui rend le parcours faisable.\n")

    resultat = pipeline.construire(
        database, sauts=options.sauts, plafond_par_saut=options.plafond,
        seuil=options.seuil, semences_max=options.semences,
        charger_neo4j=not options.sans_neo4j)

    exploration = resultat["exploration"]
    print(f"  adresses de depart      : {resultat['semences']}")
    print(f"  adresses interrogees    : {exploration['adresses_interrogees']}")
    print(f"    dont appels reseau    : {exploration['appels_reseau']}")
    print(f"    dont lectures du cache: {exploration['lectures_cache']}")
    print(f"  duree                   : {exploration['duree_s']} s")
    print(f"  transactions collectees : {resultat['graphe']['transactions']}")
    print(f"  adresses dans le graphe : {resultat['graphe']['adresses']}")
    if exploration["adresses_ecartees_plafond"]:
        print(f"  ecartees par le plafond : "
              f"{exploration['adresses_ecartees_plafond']}  "
              f"(le parcours est borne, pas exhaustif)")

    print("\n  progression saut par saut :")
    for etape in exploration["par_saut"]:
        print(f"    saut {etape['saut']} : {etape['adresses_atteintes']:4d} adresses "
              f"atteintes, {etape['adresses_poursuivies']:3d} poursuivies, "
              f"{etape['transactions_connues']:4d} transactions connues")
    return resultat


def montrer_propagation(resultat: dict) -> None:
    titre("PROPAGATION DE LA CONTAMINATION")
    propagation = resultat["propagation"]
    print(f"  adresses touchees : {propagation['adresses_contaminees']}")
    print("\n  repartition par distance a une adresse sanctionnee :")
    for saut, nombre in sorted(propagation["par_saut"].items()):
        libelle = "adresses sanctionnees (depart)" if saut == "0" \
            else f"a {saut} saut{'s' if int(saut) > 1 else ''}"
        print(f"    {libelle:<34} {nombre}")
    print(f"\n  transactions traitees          : {propagation['transactions_traitees']}")
    print(f"  ignorees sous le seuil         : {propagation['ignorees_sous_le_seuil']}")
    print(f"  frontiere non exploree         : {propagation['frontiere_non_exploree']}"
          f"   (ce qu'un saut de plus revelerait)")


def montrer_beneficiaires(database, limite: int = 10) -> list[dict]:
    titre("BENEFICIAIRES INDIRECTS — LE RESULTAT DU PROJET")
    print("  Ces adresses ne figurent sur aucune liste de sanctions.")
    print("  Elles ont pourtant recu de l'argent qui vient d'une adresse gelee.\n")

    lignes = list(database[config.COLL_CONTAMINATIONS]
                  .find({"sanctionnee": False, "valeur_contaminee_satoshi": {"$gt": 0}},
                        {"_id": 0})
                  .sort("valeur_contaminee_satoshi", -1).limit(limite))
    if not lignes:
        print("  aucun beneficiaire indirect trouve")
        return []

    print(f"  {'#':<3} {'adresse':<36} {'part':>8}  {'valeur contaminee':>20}  saut")
    print("  " + "-" * 74)
    for n, ligne in enumerate(lignes, 1):
        print(f"  {n:<3} {ligne['adresse']:<36} {ligne['part_pourcent']:>7.2f}%  "
              f"{btc(ligne['valeur_contaminee_satoshi']):>20}  "
              f"{ligne['saut']:>4}")
    return lignes


def montrer_chaine(adresse: str, sauts_max: int) -> None:
    """Affiche le chemin complet entre une entite sanctionnee et l'adresse.

    C'est la piece a conviction : non pas « cette adresse est contaminee a
    25 % », mais « voici par ou l'argent est passe ».
    """
    titre(f"LA CHAINE, ETAPE PAR ETAPE\n{adresse}")
    try:
        with neo4j_store.pilote() as driver, driver.session() as session:
            chemins = neo4j_store.chaine_vers(session, adresse, sauts_max)
    except Exception as echec:  # noqa: BLE001
        print(f"  Neo4j indisponible ({type(echec).__name__}) — chaine non affichee.")
        print("  Le calcul de contamination, lui, ne depend pas de Neo4j.")
        return

    if not chemins:
        print("  aucun chemin trouve")
        return

    for chemin in chemins[:1]:
        print(f"  chemin de {chemin['sauts']} saut(s) :\n")
        for etape in chemin["etapes"]:
            if etape["type"] == "adresse":
                nom = etape.get("detenteur") or ""
                part = etape.get("part")
                suffixe = f"  [{nom}]" if nom else ""
                if part:
                    suffixe += f"  contamine a {part:.2f} %"
                print(f"      ADRESSE      {etape['valeur']}{suffixe}")
            else:
                print(f"           |")
                print(f"      transaction  {etape['valeur'][:32]}...")
                print(f"           v")


def montrer_etat(database) -> None:
    titre("ETAT")
    contaminations = database[config.COLL_CONTAMINATIONS]
    total = contaminations.count_documents({})
    if not total:
        print("  aucun graphe construit. Lancez le script sans --etat.")
        return
    print(f"  adresses dans le calcul   : {total}")
    print(f"  adresses sanctionnees     : {contaminations.count_documents({'sanctionnee': True})}")
    print(f"  contaminees a plus de 50 %: {contaminations.count_documents({'sanctionnee': False, 'part': {'$gte': 0.5}})}")
    print(f"  contaminees a plus de 10 %: {contaminations.count_documents({'sanctionnee': False, 'part': {'$gte': 0.1}})}")
    dernier = list(database[config.COLL_GRAPHE_RUNS]
                   .find({}, {"_id": 0}).sort("construit_a", -1).limit(1))
    if dernier:
        print(f"  derniere construction     : {dernier[0].get('construit_a')}")
        print(f"  parametres                : {dernier[0].get('parametres')}")


def main() -> int:
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument("--etat", action="store_true",
                           help="afficher sans reconstruire")
    analyseur.add_argument("--sauts", type=int, default=config.GRAPHE_SAUTS)
    analyseur.add_argument("--plafond", type=int,
                           default=config.GRAPHE_PLAFOND_PAR_SAUT,
                           help="adresses poursuivies par saut")
    analyseur.add_argument("--seuil", type=float, default=config.GRAPHE_SEUIL)
    analyseur.add_argument("--semences", type=int, default=config.GRAPHE_SEMENCES_MAX)
    analyseur.add_argument("--sans-neo4j", action="store_true")
    options = analyseur.parse_args()

    logging.basicConfig(level=logging.INFO, format="  %(message)s")

    client = store.connect()
    database = client[config.MONGO_DB]
    try:
        if options.etat:
            montrer_etat(database)
            beneficiaires = montrer_beneficiaires(database)
            if beneficiaires and not options.sans_neo4j:
                montrer_chaine(beneficiaires[0]["adresse"], options.sauts)
            return 0

        resultat = construire(database, options)
        montrer_propagation(resultat)
        beneficiaires = montrer_beneficiaires(database)
        if beneficiaires and not options.sans_neo4j:
            montrer_chaine(beneficiaires[0]["adresse"], options.sauts)
        return 0
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
