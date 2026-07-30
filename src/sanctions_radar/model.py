"""Le vocabulaire commun du projet : ce qu'est un portefeuille sanctionne.

OFAC et OpenSanctions ne publient pas du tout la meme chose. OFAC livre un CSV
sans en-tete ou les adresses crypto sont noyees dans un champ de texte libre ;
OpenSanctions livre du JSON structure au format FollowTheMoney. Les deux
parseurs convergent vers le meme objet, defini ici une fois pour toutes.

Ces objets sont **geles** (`frozen=True`) : une fois qu'un portefeuille est
construit, personne ne peut le modifier a distance. Sur un pipeline ou la meme
adresse traverse plusieurs etapes, c'est ce qui garantit qu'une etape ne
corrompt pas silencieusement le travail de la precedente.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Les deux sources autorisees. Toute autre valeur est un bug de parseur.
SOURCE_OFAC = "OFAC-SDN"
SOURCE_OPENSANCTIONS = "OpenSanctions"


@dataclass(frozen=True)
class SanctionedWallet:
    """Un portefeuille crypto rattache a une entite sous sanction.

    La cle naturelle est le couple ``(chain, address)`` : c'est elle qui rend
    le rafraichissement quotidien idempotent. Deux sources qui publient la meme
    adresse Bitcoin produisent une seule ligne en base, avec deux sources.
    """

    chain: str                     # "BTC", "ETH", "TRX"... (vocabulaire de chains.py)
    address: str                   # forme canonique, voir chains.canonical_address
    source: str                    # SOURCE_OFAC ou SOURCE_OPENSANCTIONS
    source_id: str                 # identifiant chez la source, pour remonter a l'origine
    holder: str | None = None      # nom de l'entite qui detient le portefeuille
    programs: tuple[str, ...] = () # programmes de sanction (ex. "DPRK3", "SDNTK")
    datasets: tuple[str, ...] = () # listes d'origine cote OpenSanctions
    # Vrai quand la devise annoncee par la source et le format de l'adresse ne
    # concordent pas. On garde la ligne mais on trace le doute.
    currency_disagreement: bool = False
    # Vrai quand la somme de controle de l'adresse a pu etre verifiee. Faux
    # pour les familles exotiques (SOL, XRP, ADA...) acceptees sur la parole de
    # la source. Un analyste doit pouvoir faire la difference.
    address_validated: bool = True

    @property
    def key(self) -> tuple[str, str]:
        return (self.chain, self.address)


@dataclass(frozen=True)
class IngestionReport:
    """Ce qu'une passe d'ingestion a reellement fait. Sert aux logs et aux tests.

    Un compteur par cas de rejet, parce qu'un parseur qui jette 40 % de ses
    lignes en silence est un parseur qu'on decouvre casse trois semaines trop
    tard.
    """

    source: str
    bytes_read: int = 0
    records_seen: int = 0        # enregistrements bruts parcourus
    wallets_kept: int = 0        # portefeuilles retenus
    rejected_unknown_chain: int = 0   # format d'adresse non reconnu
    rejected_empty: int = 0           # adresse vide ou absente
    disagreements: int = 0            # devise annoncee != format detecte
    interruptions: int = 0            # coupures reseau rattrapees
    duration_s: float = 0.0
    notes: tuple[str, ...] = field(default_factory=tuple)

    def as_dict(self) -> dict:
        return {
            "source": self.source,
            "bytes_read": self.bytes_read,
            "records_seen": self.records_seen,
            "wallets_kept": self.wallets_kept,
            "rejected_unknown_chain": self.rejected_unknown_chain,
            "rejected_empty": self.rejected_empty,
            "disagreements": self.disagreements,
            "interruptions": self.interruptions,
            "duration_s": round(self.duration_s, 2),
            "notes": list(self.notes),
        }
