"""Demonstration reproductible de la chaine temps reel.

    python scripts/demo_phase2.py            # etat + rejeu + alertes
    python scripts/demo_phase2.py --etat     # etat seul, sans rien injecter
    python scripts/demo_phase2.py --rejeu    # rejeu seul

CE QUE CETTE DEMONSTRATION PROUVE, ET CE QU'ELLE NE PROUVE PAS
---------------------------------------------------------------
Elle prouve que la chaine complete fonctionne : une transaction impliquant une
adresse reellement sanctionnee par l'OFAC entre dans Kafka, est criblee, et
produit une alerte nominative en base.

Elle ne pretend pas que cette transaction vient de se produire. Les adresses
sanctionnees sont gelees ou abandonnees : elles n'emettent quasiment plus rien.
Les transactions rejouees sont **reelles et inscrites dans la blockchain**,
recuperees via mempool.space, mais elles datent. Chaque alerte issue du rejeu
porte `origine: "rejeu"` en base — impossible de la confondre avec une
detection en direct.
"""

from __future__ import annotations

import argparse
import logging
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sanctions_radar import config, store          # noqa: E402
from sanctions_radar.streaming import replay       # noqa: E402

SEPARATEUR = "=" * 74


def titre(texte: str) -> None:
    print(f"\n{SEPARATEUR}\n{texte}\n{SEPARATEUR}")


def satoshis(valeur: int) -> str:
    """Un satoshi vaut un cent-millionieme de bitcoin."""
    return f"{valeur:,} sat ({valeur / 1e8:.8f} BTC)".replace(",", " ")


def etat(database) -> None:
    titre("ETAT DE LA PLATEFORME")

    surveillees = store.load_screening_set(database, config.CHAINE_SURVEILLEE)
    print(f"  adresses {config.CHAINE_SURVEILLEE} surveillees : {len(surveillees)}")

    alertes = database[config.COLL_ALERTES]
    retenues = database[config.COLL_TX_RETENUES]
    print(f"  alertes en base                : {alertes.count_documents({})}")
    print(f"    dont issues du flux direct   : {alertes.count_documents({'origine': 'direct'})}")
    print(f"    dont issues du rejeu         : {alertes.count_documents({'origine': 'rejeu'})}")
    print(f"  transactions retenues          : {retenues.count_documents({})}")

    derniere = list(database[config.COLL_METRIQUES]
                    .find({}, {"_id": 0}).sort("mesuree_a", -1).limit(1))
    if derniere:
        m = derniere[0]
        fenetre = m.get("fenetre_recente_s", 60)
        print("\n  dernieres metriques du consommateur :")
        print(f"    transactions criblees   : {m.get('transactions_traitees')}")
        print(f"    debit moyen             : {m.get('debit_moyen_tx_s')} tx/s")
        print(f"    messages illisibles     : {m.get('messages_illisibles')}")
        print(f"\n    etat courant (sur {fenetre} s) :")
        print(f"      latence mediane       : {m.get('latence_mediane_recente_ms')} ms")
        print(f"      latence p95           : {m.get('latence_p95_recente_ms')} ms")
        print(f"      echantillon           : {m.get('echantillon_recent')} transactions")
        print(f"\n    historique (sur {m.get('echantillon_latence')} transactions) :")
        print(f"      latence mediane       : {m.get('latence_mediane_ms')} ms")
        print(f"      latence p95           : {m.get('latence_p95_ms')} ms")
        print(f"      latence maximale      : {m.get('latence_max_ms')} ms")
        if (m.get("latence_p95_ms") or 0) > 10 * (m.get("latence_p95_recente_ms") or 1):
            print("      (un ecart de cet ordre entre les deux fenetres signale")
            print("       un incident passe dont le rattrapage est encore compte)")
    else:
        print("\n  aucune metrique encore enregistree "
              "(le consommateur publie toutes les 30 s)")


def injecter(database) -> int:
    titre("REJEU DE TRANSACTIONS REELLES D'ADRESSES SANCTIONNEES")
    print("  Source : mempool.space — transactions confirmees dans la blockchain.")
    print("  Ces adresses figurent reellement sur la liste SDN du Tresor americain.\n")

    try:
        resume = replay.rejouer(database, nb_adresses=3, tx_max_par_adresse=8)
    except replay.HistoriqueIndisponible as echec:
        print(f"  ECHEC : {echec}\n")
        print("  Le rejeu a besoin d'une source d'historique publique. Les deux")
        print("  sources connues ont ete essayees sans succes. Verifiez votre")
        print("  connexion, puis relancez. Le criblage du flux direct, lui,")
        print("  continue de fonctionner : voir `docker compose logs criblage`.")
        return 0

    for entree in resume["adresses_rejouees"]:
        print(f"    {entree['adresse']}")
        print(f"      detenteur : {entree['detenteur']}")
        print(f"      historique disponible : {entree['transactions_disponibles']} "
              f"transactions (source : {entree.get('source')})")
    print(f"\n  -> {resume['transactions_publiees']} transactions publiees dans "
          f"{config.KAFKA_TOPIC_TX}")
    return resume["transactions_publiees"]


def attendre_alertes(database, avant: int, attente_max_s: int = 90) -> None:
    titre("ATTENTE DU CRIBLAGE")
    print(f"  {avant} alerte(s) avant injection. Le consommateur travaille...\n")

    debut = time.time()
    apres = avant
    while time.time() - debut < attente_max_s:
        apres = database[config.COLL_ALERTES].count_documents({})
        if apres > avant:
            time.sleep(3)   # laisse le lot se terminer
            apres = database[config.COLL_ALERTES].count_documents({})
            break
        time.sleep(2)

    ecoule = time.time() - debut
    if apres > avant:
        print(f"  -> {apres - avant} nouvelle(s) alerte(s) en {ecoule:.1f} s")
    else:
        print(f"  -> aucune nouvelle alerte apres {ecoule:.0f} s.")
        print("     Verifiez que le service `criblage` tourne : "
              "docker compose logs criblage")


def montrer_alertes(database, limite: int = 8) -> None:
    titre("ALERTES")
    curseur = (database[config.COLL_ALERTES]
               .find({}, {"_id": 0})
               .sort("detectee_a", -1).limit(limite))
    lignes = list(curseur)
    if not lignes:
        print("  aucune alerte en base")
        return

    for n, a in enumerate(lignes, 1):
        print(f"\n  [{n}] {a.get('sens', '?')}")
        print(f"      adresse    : {a['adresse']}  ({a['role']})")
        print(f"      detenteur  : {a.get('detenteur') or 'non renseigne'}")
        print(f"      montant    : {satoshis(a.get('valeur_satoshi', 0))}")
        print(f"      transaction: {a['txid']}")
        print(f"      origine    : {a.get('origine')}   "
              f"statut : {a.get('statut_confirmation')}")
        print(f"      latence de detection : "
              f"{a.get('latence_detection_s', 0) * 1000:.0f} ms")


def main() -> int:
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument("--etat", action="store_true",
                           help="afficher l'etat sans rien injecter")
    analyseur.add_argument("--rejeu", action="store_true",
                           help="injecter le rejeu sans afficher l'etat complet")
    options = analyseur.parse_args()

    logging.basicConfig(level=logging.INFO, format="  %(message)s")

    client = store.connect()
    database = client[config.MONGO_DB]
    try:
        if options.etat:
            etat(database)
            montrer_alertes(database)
            return 0

        if not options.rejeu:
            etat(database)

        avant = database[config.COLL_ALERTES].count_documents({})
        if injecter(database):
            attendre_alertes(database, avant)
        montrer_alertes(database)

        if not options.rejeu:
            etat(database)
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
