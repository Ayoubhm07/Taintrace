"""Mesure les deux sources en direct, sans base de donnees.

A quoi ca sert : verifier que les parseurs tiennent face aux vraies listes, et
produire les chiffres qui figurent dans le README. Aucune valeur du README ne
doit etre estimee — elles sortent toutes d'ici.

    python scripts/mesure_sources.py            # les deux sources
    python scripts/mesure_sources.py ofac       # OFAC seul (5,6 Mo, ~15 s)
"""

from __future__ import annotations

import collections
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from sanctions_radar import config                      # noqa: E402
from sanctions_radar.http_stream import (               # noqa: E402
    StreamStats, fetch_bytes, iter_lines,
)
from sanctions_radar.sources import ofac, opensanctions  # noqa: E402


def _resume(titre: str, portefeuilles, rapport, stats: StreamStats) -> None:
    print(f"\n{'=' * 68}\n{titre}\n{'=' * 68}")
    debit = stats.bytes_read / 1e6 / rapport.duration_s if rapport.duration_s else 0
    print(f"  transfert        : {stats.bytes_read / 1e6:8.2f} Mo en "
          f"{rapport.duration_s:6.1f} s  ({debit:.2f} Mo/s)")
    print(f"  coupures reseau  : {stats.interruptions} (rattrapees par en-tete Range)")
    print(f"  enregistrements  : {rapport.records_seen}")
    print(f"  portefeuilles    : {rapport.wallets_kept}")
    print(f"  rejets (format)  : {rapport.rejected_unknown_chain}")
    print(f"  incoherences     : {rapport.disagreements}")

    par_chaine = collections.Counter(p.chain for p in portefeuilles)
    non_verifiees = sum(1 for p in portefeuilles if not p.address_validated)
    print(f"  non verifiables  : {non_verifiees} (familles sans somme de controle connue)")
    print("\n  repartition par chaine :")
    for chaine, nombre in par_chaine.most_common(12):
        print(f"    {chaine:<8} {nombre:5d}")


def mesure_ofac() -> None:
    stats = StreamStats()
    payload = fetch_bytes(config.OFAC_SDN_URL, stats)
    portefeuilles, rapport = ofac.parse_sdn_xml(payload)
    _resume("OFAC — Specially Designated Nationals (XML)", portefeuilles, rapport, stats)


def mesure_opensanctions() -> None:
    stats = StreamStats()
    portefeuilles, rapport = opensanctions.parse_stream(
        iter_lines(config.OPENSANCTIONS_URL, stats))
    _resume("OpenSanctions — collection `sanctions`", portefeuilles, rapport, stats)
    print(f"  reprise supportee par le serveur : {stats.resume_supported}")


if __name__ == "__main__":
    quoi = sys.argv[1].lower() if len(sys.argv) > 1 else "tout"
    if quoi in ("tout", "ofac"):
        mesure_ofac()
    if quoi in ("tout", "opensanctions", "os"):
        mesure_opensanctions()
