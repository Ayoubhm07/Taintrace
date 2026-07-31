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

from sanctions_radar import config, store             # noqa: E402
from sanctions_radar.streaming import alerts, replay  # noqa: E402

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


def reinitialiser(database) -> None:
    """Efface alertes et dossiers pour que la demonstration soit rejouable.

    POURQUOI CETTE OPTION EXISTE
    -----------------------------
    L'ecriture des alertes est idempotente : la cle unique est le `txid`. C'est
    indispensable en exploitation — Kafka livre au moins une fois, et rejouer
    un message ne doit pas creer une seconde alerte.

    Mais le rejeu republie **toujours les memes** transactions historiques.
    Consequence constatee le 31/07/2026 : au second passage, zero nouvelle
    alerte, zero dossier rouvert, ecran inchange. La demonstration ne
    fonctionnait donc qu'une seule fois — ce qui contredisait la promesse
    « un inconnu peut rejouer la demonstration ».

    Les deux besoins sont legitimes et opposes. On les separe : l'idempotence
    reste la regle, et la remise a zero est un geste explicite, reserve a la
    demonstration.
    """
    titre("REMISE A ZERO DE LA DEMONSTRATION")
    alertes = database[config.COLL_ALERTES].count_documents({})
    dossiers = database[config.COLL_DOSSIERS].count_documents({})
    database[config.COLL_ALERTES].delete_many({})
    database[config.COLL_DOSSIERS].delete_many({})
    database[config.COLL_TX_RETENUES].delete_many({})
    print(f"  {alertes} alerte(s) et {dossiers} dossier(s) effaces.")
    print("  Seules les donnees de demonstration sont touchees : la liste de")
    print("  criblage, le graphe et les metriques restent intacts.")


def injecter(database) -> int:
    titre("REJEU DE TRANSACTIONS REELLES D'ADRESSES SANCTIONNEES")
    print("  Source : blockchain publique — transactions deja confirmees.")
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
        print(f"  -> aucune nouvelle alerte apres {ecoule:.0f} s.\n")
        if avant:
            # Cas de loin le plus frequent, et le plus deroutant : la
            # demonstration a deja tourne, les transactions sont deja connues.
            print(f"     CAUSE PROBABLE : ces {avant} alertes existent deja.")
            print("     Le rejeu republie toujours les MEMES transactions, et")
            print("     l'ecriture est idempotente : rien n'est cree deux fois.")
            print("\n     Pour repartir de zero :")
            print("       python scripts/demo_phase2.py --reinitialiser --rejeu")
        else:
            print("     Verifiez que le service `criblage` tourne :")
            print("       docker compose logs criblage")


def montrer_alertes(database, limite: int = 5) -> None:
    titre("ALERTES — un evenement, une alerte")
    curseur = (database[config.COLL_ALERTES]
               .find({}, {"_id": 0})
               .sort("detectee_a", -1).limit(limite))
    lignes = list(curseur)
    if not lignes:
        print("  aucune alerte en base")
        return

    for n, a in enumerate(lignes, 1):
        print(f"\n  [{n}] {a.get('gravite', '?').upper()} — {a.get('sens', '?')}")
        print(f"      transaction : {a['txid']}")
        print(f"      dossier     : {a.get('dossier_id')}")
        print(f"      valeur exposee : {satoshis(a.get('valeur_exposee_satoshi', 0))}")
        print(f"      origine : {a.get('origine')}   "
              f"statut : {a.get('statut_confirmation')}   "
              f"latence : {a.get('latence_detection_s', 0) * 1000:.0f} ms")
        correspondances = a.get("correspondances") or []
        print(f"      {len(correspondances)} adresse(s) touchee(s) "
              f"dans CETTE seule alerte :")
        for c in correspondances[:4]:
            marque = "LISTE OFFICIELLE" if c.get("sur_liste_officielle") else "deduite"
            print(f"        {c['adresse']}  ({c['role']}, {marque})")
            print(f"          {satoshis(c['valeur_satoshi'])}  "
                  f"— {c.get('detenteur') or 'detenteur inconnu'}")
        if len(correspondances) > 4:
            print(f"        … et {len(correspondances) - 4} autre(s)")


def montrer_dossiers(database, limite: int = 6) -> None:
    """La file de travail : ce sur quoi un analyste ouvre sa journee."""
    titre("DOSSIERS — la file de travail de l'analyste")
    dossiers = alerts.file_de_travail(database, limite)
    if not dossiers:
        print("  aucun dossier ouvert")
        return

    print(f"  {'gravite':<10} {'entite':<26} {'alertes':>8}  "
          f"{'valeur exposee':>22}  statut")
    print("  " + "-" * 78)
    for d in dossiers:
        print(f"  {d.get('gravite', '?'):<10} {str(d.get('entite'))[:24]:<26} "
              f"{d.get('nb_alertes', 0):>8}  "
              f"{satoshis(d.get('valeur_exposee_satoshi', 0)):>22}  "
              f"{d.get('statut')}")

    total_alertes = database[config.COLL_ALERTES].count_documents({})
    total_dossiers = database[config.COLL_DOSSIERS].count_documents({})
    print(f"\n  {total_alertes} alerte(s) regroupee(s) en {total_dossiers} dossier(s).")
    print("  C'est ce regroupement qui evite la fatigue d'alerte : un analyste")
    print("  ouvre des dossiers, pas des lignes de journal.")


def main() -> int:
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument("--etat", action="store_true",
                           help="afficher l'etat sans rien injecter")
    analyseur.add_argument("--rejeu", action="store_true",
                           help="injecter le rejeu sans afficher l'etat complet")
    analyseur.add_argument("--reinitialiser", action="store_true",
                           help="effacer alertes et dossiers avant de rejouer, "
                                "pour que la demonstration reparte de zero")
    options = analyseur.parse_args()

    logging.basicConfig(level=logging.INFO, format="  %(message)s")

    client = store.connect()
    database = client[config.MONGO_DB]
    try:
        if options.etat:
            etat(database)
            montrer_alertes(database)
            montrer_dossiers(database)
            return 0

        if options.reinitialiser:
            reinitialiser(database)

        if not options.rejeu:
            etat(database)

        avant = database[config.COLL_ALERTES].count_documents({})
        if injecter(database):
            attendre_alertes(database, avant)
        montrer_alertes(database)
        montrer_dossiers(database)

        if not options.rejeu:
            etat(database)
    finally:
        client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
