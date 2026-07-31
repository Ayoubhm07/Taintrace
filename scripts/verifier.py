"""Vérifier une adresse avant d'accepter un paiement.

    python scripts/verifier.py 1KGf2X44fTz3oXhEn3C9e8YYNsPQQoMsfW
    python scripts/verifier.py <adresse> --rapide     # sans appel réseau
    python scripts/verifier.py --demo                 # les 4 cas de figure

C'est l'outil qu'une entreprise utiliserait réellement : une adresse entre,
un verdict sort. Le graphe et les pourcentages servent à justifier ce verdict,
pas à le produire.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sanctions_radar import config, store                      # noqa: E402
from sanctions_radar.graphe import verification                # noqa: E402
from sanctions_radar.graphe.verification import (              # noqa: E402
    ALERTE, INDETERMINE, REFUS, RIEN_TROUVE, VIGILANCE,
)

BANDEAU = {
    REFUS: ("REFUS", "N'ENCAISSEZ PAS. Transaction interdite par la loi."),
    ALERTE: ("ALERTE", "Blocage recommandé + déclaration de soupçon."),
    VIGILANCE: ("VIGILANCE", "Encaissement possible, enquête requise."),
    RIEN_TROUVE: ("RIEN TROUVÉ", "Aucun lien détecté. Encaissement possible."),
    INDETERMINE: ("INDÉTERMINÉ", "Vérification impossible. Ne décidez pas seul."),
}


def afficher(v) -> None:
    titre, consigne = BANDEAU.get(v.verdict, ("?", ""))
    largeur = 72
    print("\n" + "=" * largeur)
    print(f"  {titre}".ljust(largeur))
    print("=" * largeur)
    print(f"  adresse        : {v.adresse}")
    if v.detenteur:
        print(f"  détenteur      : {v.detenteur}")
    if v.part:
        print(f"  part contaminée: {v.part * 100:.2f} %")
    if v.saut is not None:
        print(f"  distance       : {v.saut} transaction(s) d'une adresse sanctionnée")
    print(f"\n  {v.motif}")
    print(f"\n  >>> {consigne}")

    if v.sources_contaminees:
        print("\n  fonds reçus depuis des adresses déjà identifiées :")
        for s in v.sources_contaminees[:5]:
            print(f"    {s['adresse_source']}  "
                  f"({s['part_source_pourcent']:.1f} % contaminée)  "
                  f"{s['montant_satoshi'] / 1e8:.8f} BTC")

    if v.chemin:
        print(f"\n  preuve — transactions du chemin :")
        for txid in v.chemin:
            print(f"    https://blockstream.info/tx/{txid}")

    print(f"\n  [niveau {v.niveau_atteint} · {v.duree_ms:.1f} ms]")


def demonstration(database) -> None:
    """Les quatre cas qu'une entreprise rencontre."""
    cas = [
        ("Un client sanctionné se présente",
         "12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h"),
        ("Un client dont l'argent vient d'une entité gelée, à 3 virements",
         "1KGf2X44fTz3oXhEn3C9e8YYNsPQQoMsfW"),
        ("Un client dont l'argent est partiellement contaminé",
         "1M4wAEiCSDuQLAyqYSn3JwGev41gN7Q4Et"),
        ("Un client ordinaire, jamais vu",
         "bc1qeandws6k5jqxsjn7dw08pfkgnd64l4sw6uv49u"),
    ]
    for intitule, adresse in cas:
        print("\n\n" + "#" * 72)
        print(f"#  CAS : {intitule}")
        print("#" * 72)
        afficher(verification.verifier(database, adresse))


def main() -> int:
    analyseur = argparse.ArgumentParser(description=__doc__)
    analyseur.add_argument("adresse", nargs="?", help="adresse Bitcoin à vérifier")
    analyseur.add_argument("--rapide", action="store_true",
                           help="niveaux 1 et 2 seulement, aucun appel réseau")
    analyseur.add_argument("--demo", action="store_true",
                           help="dérouler les quatre cas de figure")
    options = analyseur.parse_args()

    if not options.adresse and not options.demo:
        analyseur.error("donnez une adresse, ou utilisez --demo")

    client = store.connect()
    database = client[config.MONGO_DB]
    try:
        if options.demo:
            demonstration(database)
            return 0
        verdict = verification.verifier(
            database, options.adresse,
            verification_directe=not options.rapide)
        afficher(verdict)
        # Code de sortie exploitable par un script d'encaissement :
        # 0 = on peut encaisser, 1 = intervention humaine requise.
        return 0 if verdict.encaissable else 1
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
