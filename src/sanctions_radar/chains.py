"""Reconnaissance et normalisation des adresses de portefeuilles crypto.

POURQUOI CE MODULE EXISTE
-------------------------
Mesure du 29/07/2026 sur la collection `sanctions` d'OpenSanctions :
2 706 entites `CryptoWallet`, dont **1 303 sans champ `currency`** (48 %).
Si on jetait ces 1 303 portefeuilles on perdrait la moitie de la liste ; si on
les gardait sans savoir a quelle chaine ils appartiennent on criblerait des
adresses Ethereum contre un flux Bitcoin. La seule issue est de deduire la
chaine depuis le *format* de l'adresse.

Ce module ne fait que ca, et il ne fait que des fonctions pures : pas d'I/O,
pas d'etat, pas d'horloge. C'est ce qui le rend testable exhaustivement — et
c'est le coeur du criblage, donc la partie qui doit etre juste.

CE QUE CE MODULE NE PROMET PAS
------------------------------
Une adresse Bitcoin "historique" (commencant par 1 ou 3) est *bit pour bit*
identique a une adresse Bitcoin Cash au format hérité : meme alphabet, meme
octet de version, meme somme de controle. Aucun code au monde ne peut les
distinguer. On renvoie BTC et on le documente, plutot que de pretendre.
"""

from __future__ import annotations

import hashlib
import re
from typing import NamedTuple

# --------------------------------------------------------------------------
# Base58 (Bitcoin et derives)
# --------------------------------------------------------------------------

_B58_ALPHABET = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"
_B58_INDEX = {c: i for i, c in enumerate(_B58_ALPHABET)}

# Octet de version -> chaine. Table issue des specifications de chaque projet.
# Note : 0x00 et 0x05 sont partages par Bitcoin et Bitcoin Cash (format herite).
_B58_VERSION_TO_CHAIN = {
    0x00: "BTC",    # Bitcoin  P2PKH   -> commence par 1
    0x05: "BTC",    # Bitcoin  P2SH    -> commence par 3
    0x30: "LTC",    # Litecoin P2PKH   -> commence par L
    0x32: "LTC",    # Litecoin P2SH    -> commence par M
    0x1E: "DOGE",   # Dogecoin P2PKH   -> commence par D
    0x16: "DOGE",   # Dogecoin P2SH    -> commence par 9 ou A
    0x4C: "DASH",   # Dash             -> commence par X
    0x41: "TRX",    # Tron             -> commence par T
}

# Zcash utilise un prefixe de version sur DEUX octets.
_B58_VERSION2_TO_CHAIN = {
    (0x1C, 0xB8): "ZEC",   # Zcash adresse transparente -> commence par t1
    (0x1C, 0xBD): "ZEC",   # Zcash transparente P2SH    -> commence par t3
}


def _b58_decode(text: str) -> bytes | None:
    """Decode une chaine base58 en octets. Renvoie None si un caractere est invalide."""
    acc = 0
    for char in text:
        digit = _B58_INDEX.get(char)
        if digit is None:
            return None
        acc = acc * 58 + digit
    body = acc.to_bytes((acc.bit_length() + 7) // 8, "big") if acc else b""
    # En base58, chaque '1' de tete represente un octet nul de tete.
    leading_zeros = len(text) - len(text.lstrip("1"))
    return b"\x00" * leading_zeros + body


def _b58check_payload(address: str) -> bytes | None:
    """Verifie la somme de controle base58check et renvoie la charge utile.

    La somme de controle est les 4 premiers octets de sha256(sha256(charge)).
    Une adresse dont la somme ne tombe pas juste est une faute de frappe ou un
    faux : on la rejette plutot que de l'ajouter a la liste de criblage.
    """
    if not 25 <= len(address) <= 36:
        return None
    raw = _b58_decode(address)
    if raw is None or len(raw) < 5:
        return None
    payload, checksum = raw[:-4], raw[-4:]
    expected = hashlib.sha256(hashlib.sha256(payload).digest()).digest()[:4]
    return payload if checksum == expected else None


# --------------------------------------------------------------------------
# Bech32 / Bech32m (BIP-173 et BIP-350)
# --------------------------------------------------------------------------

_BECH32_CHARSET = "qpzry9x8gf2tvdw0s3jn54khce6mua7l"
_BECH32_CONST = 1           # constante finale bech32   (SegWit v0)
_BECH32M_CONST = 0x2BC830A3  # constante finale bech32m  (SegWit v1+, Taproot)

# Bitcoin Cash n'y figure pas : son format CashAddr utilise une somme de
# controle differente de bech32 malgre une apparence voisine. Le pretendre
# reconnaissable ici serait faux.
_BECH32_HRP_TO_CHAIN = {
    "bc": "BTC",     # Bitcoin  mainnet
    "ltc": "LTC",    # Litecoin mainnet
    "bnb": "BNB",    # BNB Beacon Chain
}


def _bech32_polymod(values: list[int]) -> int:
    """Somme de controle bech32, transcrite depuis le BIP-173."""
    generator = (0x3B6A57B2, 0x26508E6D, 0x1EA119FA, 0x3D4233DD, 0x2A1462B3)
    chk = 1
    for value in values:
        top = chk >> 25
        chk = ((chk & 0x1FFFFFF) << 5) ^ value
        for i, g in enumerate(generator):
            if (top >> i) & 1:
                chk ^= g
    return chk


def _bech32_hrp_expand(hrp: str) -> list[int]:
    return [ord(c) >> 5 for c in hrp] + [0] + [ord(c) & 31 for c in hrp]


def _bech32_hrp(address: str) -> str | None:
    """Renvoie la partie lisible (avant le separateur) si la somme de controle est bonne."""
    # Bech32 interdit de melanger majuscules et minuscules dans une meme adresse.
    if address != address.lower() and address != address.upper():
        return None
    address = address.lower()
    if not 8 <= len(address) <= 90:
        return None
    pos = address.rfind("1")
    if pos < 1 or pos + 7 > len(address):
        return None
    hrp, data_part = address[:pos], address[pos + 1:]
    values = []
    for char in data_part:
        index = _BECH32_CHARSET.find(char)
        if index < 0:
            return None
        values.append(index)
    checksum = _bech32_polymod(_bech32_hrp_expand(hrp) + values)
    if checksum not in (_BECH32_CONST, _BECH32M_CONST):
        return None
    return hrp


# --------------------------------------------------------------------------
# Autres familles d'adresses
# --------------------------------------------------------------------------

_RE_ETH = re.compile(r"^0x[0-9a-fA-F]{40}$")
# Monero : 95 caracteres base58, commence par 4 (standard) ou 8 (sous-adresse).
_RE_XMR = re.compile(rf"^[48][{_B58_ALPHABET}]{{94}}$")


def detect_chain(address: str) -> str | None:
    """Deduit la chaine d'une adresse a partir de son seul format.

    Renvoie le code de chaine ("BTC", "ETH", ...) ou None si l'adresse n'est
    reconnue par aucune famille — auquel cas elle ne rejoint pas la liste de
    criblage, car une adresse non identifiee est une source de faux positifs.
    """
    if not address:
        return None
    address = address.strip()
    if not address:
        return None

    if _RE_ETH.match(address):
        return "ETH"

    hrp = _bech32_hrp(address)
    if hrp is not None:
        return _BECH32_HRP_TO_CHAIN.get(hrp)

    if _RE_XMR.match(address):
        return "XMR"

    payload = _b58check_payload(address)
    if payload:
        two = (payload[0], payload[1]) if len(payload) > 1 else None
        if two in _B58_VERSION2_TO_CHAIN:
            return _B58_VERSION2_TO_CHAIN[two]
        return _B58_VERSION_TO_CHAIN.get(payload[0])

    return None


# --------------------------------------------------------------------------
# Normalisation des codes de devise annonces par les sources
# --------------------------------------------------------------------------

# OFAC ecrit "XBT" (le code ISO du bitcoin), OpenSanctions melange "XBT" et
# "BTC" (mesure : 523 XBT + 50 BTC dans la meme collection). Sans cette table,
# la meme adresse apparaitrait deux fois sous deux chaines differentes.
_CURRENCY_ALIASES = {
    "XBT": "BTC",
    "BTC": "BTC",
    "BITCOIN": "BTC",
    "ETH": "ETH",
    "ETHER": "ETH",
    "ETHEREUM": "ETH",
    "USDT": "USDT",
    "USDC": "USDC",
    "TRX": "TRX",
    "TRON": "TRX",
    "LTC": "LTC",
    "XMR": "XMR",
    "DASH": "DASH",
    "ZEC": "ZEC",
    "BCH": "BCH",
    "DOGE": "DOGE",
    "BSV": "BSV",
    "BTG": "BTG",
    "ETC": "ETC",
    "XVG": "XVG",
    "SOL": "SOL",
    "XRP": "XRP",
    "BNB": "BNB",
    "ARB": "ARB",
    "ADA": "ADA",
}


def normalise_currency(raw: str | None) -> str | None:
    """Ramene un code de devise annonce par une source a notre vocabulaire."""
    if not raw:
        return None
    return _CURRENCY_ALIASES.get(raw.strip().upper())


def canonical_address(chain: str, address: str) -> str:
    """Forme canonique d'une adresse, pour que la comparaison soit fiable.

    Attention, la casse n'a pas le meme sens partout :
      - base58 (BTC, LTC, TRX, DOGE...) : la casse fait partie de l'adresse,
        la modifier casse la somme de controle. On ne touche a rien.
      - bech32 (bc1...) : la specification impose le tout-minuscule.
      - Ethereum : la casse encode une somme de controle facultative (EIP-55)
        mais deux ecritures designent le meme compte. On minuscule pour que la
        comparaison soit exacte.
    """
    address = address.strip()
    if chain in ("ETH", "ETC", "ARB", "USDC"):
        return address.lower()
    # On interroge le format plutot que de deviner d'apres le prefixe : cela
    # couvre toutes les versions de temoin (bc1q, bc1p, et les suivantes) sans
    # avoir a tenir une liste a jour.
    if _bech32_hrp(address) is not None:
        return address.lower()
    return address


# Familles dont ce module sait verifier la somme de controle. Pour celles-ci,
# une adresse qui echoue la verification est refusee : c'est une faute de
# frappe ou un faux, et elle n'aurait jamais correspondu a rien au criblage.
#
# BCH n'y figure volontairement pas : il possede deux formats, l'hérité
# (identique a Bitcoin, verifiable) et le CashAddr (« qpf2cphc5dku... »), que ce
# module ne sait pas verifier. Mesure du 30/07/2026 : 6 adresses CashAddr dans
# la liste SDN. Les refuser ferait perdre de vraies adresses sanctionnees pour
# la seule raison qu'on ne sait pas les lire — on les accepte en les marquant
# `validated=False`.
VALIDATABLE_CHAINS = frozenset({
    "BTC", "ETH", "ETC", "TRX", "LTC", "DOGE", "DASH",
    "ZEC", "XMR", "BNB", "USDT", "USDC", "ARB",
})

# Chaines dont les adresses sont **indiscernables** parce qu'elles partagent le
# meme format. Ce ne sont pas des erreurs de la source, ce sont des faits :
#   - Bitcoin Cash et Bitcoin SV ont forke Bitcoin et gardent son format herite ;
#   - Ethereum Classic, Arbitrum et BNB Smart Chain reprennent le format « 0x » ;
#   - Verge et Dogecoin partagent l'octet de version 0x1E.
# Sans cette table, on signalerait une incoherence a chaque occurrence.
_SAME_FORMAT_FAMILIES = (
    frozenset({"BTC", "BCH", "BSV"}),
    frozenset({"ETH", "ETC", "ARB", "BNB"}),
    frozenset({"DOGE", "XVG"}),
)

# Un jeton ne possede pas de chaine a lui : il circule sur une chaine hote.
# USDT en est l'exemple type — il existe sur Bitcoin (protocole Omni), sur
# Ethereum (ERC-20) et sur Tron (TRC-20). Mesure du 30/07/2026 : 7 adresses
# Bitcoin declarees « USDT » dans la liste SDN (SUEX, CHATEX, GARANTEX). Ce
# n'est pas une erreur d'OFAC, c'est de l'USDT-Omni.
_HOSTED_TOKENS = {
    "USDT": frozenset({"BTC", "ETH", "TRX"}),
    "USDC": frozenset({"ETH", "TRX"}),
    "ARB": frozenset({"ETH"}),
    "BNB": frozenset({"ETH", "BTC"}),
}


def _formats_are_compatible(declared: str, detected: str) -> bool:
    """Vrai si la chaine annoncee et le format observe peuvent coexister."""
    if declared == detected:
        return True
    if detected in _HOSTED_TOKENS.get(declared, frozenset()):
        return True
    return any(declared in family and detected in family
               for family in _SAME_FORMAT_FAMILIES)


class ChainResolution(NamedTuple):
    """Verdict sur une adresse : sur quelle chaine, avec quel niveau de confiance."""

    chain: str | None
    disagreement: bool = False   # la source et le format ne disent pas la meme chose
    validated: bool = False      # la somme de controle a ete verifiee


def resolve_chain(declared: str | None, address: str) -> ChainResolution:
    """Determine la chaine d'une adresse et le credit qu'on peut lui accorder.

    Deux regles, qui ne repondent pas a la meme question :

    1. **Sur "quelle chaine ?"** — ce que la source declare fait foi. Une
       autorite de sanction sait ce qu'elle publie mieux que notre heuristique.
       La detection par format n'est qu'un repli quand la declaration manque
       (le cas de 1 303 portefeuilles OpenSanctions sur 2 706).

    2. **Sur "cette adresse existe-t-elle ?"** — la source ne fait *pas* foi.
       Une somme de controle qui ne tombe pas juste est une faute de frappe, et
       aucune declaration ne la repare. Quand on sait verifier une famille
       d'adresses, on refuse ce qui echoue.

    Confondre ces deux questions etait un bug : une adresse Bitcoin erronee
    entrait dans la liste de criblage parce qu'OFAC avait ecrit "XBT" a cote.
    """
    declared_chain = normalise_currency(declared)
    detected_chain = detect_chain(address)

    # Cas 1 : le format est reconnu et verifie.
    if detected_chain is not None:
        if declared_chain is None:
            return ChainResolution(detected_chain, False, True)
        disagrees = not _formats_are_compatible(declared_chain, detected_chain)
        return ChainResolution(declared_chain, disagrees, True)

    # Cas 2 : le format n'est pas reconnu.
    if declared_chain is None:
        return ChainResolution(None, False, False)
    if declared_chain in VALIDATABLE_CHAINS:
        # On sait verifier cette famille et l'adresse echoue : on refuse.
        return ChainResolution(None, False, False)
    # Famille exotique (SOL, XRP, ADA...) dont on ne sait pas verifier le
    # format. On accepte sur parole, mais on le dit : `validated=False`.
    return ChainResolution(declared_chain, False, False)
