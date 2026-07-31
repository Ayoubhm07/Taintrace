"""Configuration du projet : tout par variables d'environnement, rien en dur.

Regle tenue partout : aucune valeur d'infrastructure n'est ecrite dans le code
metier. On lit l'environnement, on valide au demarrage, et on echoue tout de
suite avec un message clair si quelque chose manque — plutot qu'au milieu d'un
DAG a trois heures du matin.
"""

from __future__ import annotations

import os
from dataclasses import dataclass

# --- Sources de donnees -----------------------------------------------------
# La liste SDN (Specially Designated Nationals) au format XML, et NON le CSV.
# Mesure du 30/07/2026 : le champ `Remarks` du CSV est coupe a 1 000 caracteres,
# ce qui fait perdre en silence plus de la moitie des adresses crypto (463
# mentions dans le CSV contre 963 dans le XML). Voir sources/ofac.py.
OFAC_SDN_URL = os.getenv(
    "OFAC_SDN_URL",
    "https://www.treasury.gov/ofac/downloads/sdn.xml",
)

# Collection `sanctions` d'OpenSanctions et NON `default`.
# Mesure du 29/07/2026 : `sanctions` = 291 385 entites / 350 Mo / 2 706 portefeuilles.
#                        `default`   = 4 395 061 entites / 10,5 Go, dont les PEP
#                        et les registres d'entreprises, hors sujet ici.
OPENSANCTIONS_URL = os.getenv(
    "OPENSANCTIONS_URL",
    "https://data.opensanctions.org/datasets/latest/sanctions/entities.ftm.json",
)

# --- Reseau -----------------------------------------------------------------
# Mesure du 29/07/2026 : une coupure sur 350 Mo telecharges, rattrapee par une
# requete Range. Ces valeurs sont calibrees sur cette observation, pas devinees.
HTTP_READ_TIMEOUT_S = int(os.getenv("HTTP_READ_TIMEOUT_S", "90"))
HTTP_MAX_RETRIES = int(os.getenv("HTTP_MAX_RETRIES", "12"))
HTTP_CHUNK_BYTES = int(os.getenv("HTTP_CHUNK_BYTES", str(1 << 20)))  # 1 Mo
USER_AGENT = os.getenv("USER_AGENT", "sanctions-radar/1.0 (projet universitaire)")

# --- MongoDB ----------------------------------------------------------------
MONGO_URI = os.getenv("MONGO_URI", "mongodb://mongo:27017")
MONGO_DB = os.getenv("MONGO_DB", "sanctions_radar")

# Couche bronze : la donnee brute telle que la source l'a publiee, sans
# interpretation. Sert a rejouer la construction du silver quand un parseur est
# corrige, sans re-telecharger 350 Mo.
COLL_BRONZE_OFAC = "bronze_ofac"
COLL_BRONZE_OPENSANCTIONS = "bronze_opensanctions"
# Couche silver : la liste de criblage, dedupliquee, une ligne par (chaine, adresse).
COLL_SILVER_WALLETS = "silver_sanctioned_wallets"
# Journal des executions, pour repondre a "pourquoi la liste n'a pas bouge hier ?".
COLL_INGESTION_RUNS = "ingestion_runs"

# Retention du bronze, en jours. Le bronze grossit d'environ 3 200 documents par
# jour ; sans purge il finirait par remplir un disque deja a l'etroit.
BRONZE_RETENTION_DAYS = int(os.getenv("BRONZE_RETENTION_DAYS", "7"))

# ==========================================================================
# PHASE 2 — chaine temps reel
# ==========================================================================

# --- Flux Bitcoin -----------------------------------------------------------
# Diffuse les transactions au moment ou elles entrent dans le mempool.
BITCOIN_WS_URL = os.getenv("BITCOIN_WS_URL", "wss://ws.blockchain.info/inv")

WS_CONNECT_TIMEOUT_S = int(os.getenv("WS_CONNECT_TIMEOUT_S", "30"))
# Passe ce delai sans le moindre message, on considere la connexion morte.
# Mesure du 30/07/2026 : ecart median de 511 ms entre deux transactions, 1 029 ms
# au 95e centile. Un seuil de 120 s ne peut pas se declencher a tort.
WS_IDLE_TIMEOUT_S = int(os.getenv("WS_IDLE_TIMEOUT_S", "120"))
WS_MAX_BACKOFF_S = int(os.getenv("WS_MAX_BACKOFF_S", "60"))

# --- Kafka ------------------------------------------------------------------
KAFKA_BOOTSTRAP = os.getenv("KAFKA_BOOTSTRAP", "kafka:9092")
# Un seul sujet, une seule partition : le projet tourne sur une machine et un
# seul consommateur. Multiplier les partitions n'apporterait rien qu'on ne
# puisse mesurer, et ferait perdre l'ordre global des transactions.
KAFKA_TOPIC_TX = os.getenv("KAFKA_TOPIC_TX", "tx.raw")
KAFKA_GROUP_CRIBLAGE = os.getenv("KAFKA_GROUP_CRIBLAGE", "criblage")
# Retention courte : a 3 tx/s et 1,6 Ko par message, six heures pesent environ
# 100 Mo. Le disque de la machine ne permet pas la retention par defaut de
# sept jours (~2,8 Go).
KAFKA_RETENTION_HOURS = int(os.getenv("KAFKA_RETENTION_HOURS", "6"))

# --- Criblage ---------------------------------------------------------------
# Le consommateur garde la liste surveillee en memoire. Airflow la met a jour
# une fois par jour ; sans rechargement periodique, un consommateur demarre le
# lundi criblerait encore la liste du lundi le vendredi suivant.
WATCHLIST_REFRESH_S = int(os.getenv("WATCHLIST_REFRESH_S", "300"))
# Chaine surveillee. Le flux consomme est celui de Bitcoin ; les adresses des
# autres chaines restent en base mais ne sont pas criblees ici.
CHAINE_SURVEILLEE = os.getenv("CHAINE_SURVEILLEE", "BTC")

# --- Collections de la phase 2 ---------------------------------------------
COLL_ALERTES = "alertes"
# Dossiers d'enquete : les alertes regroupees par entite. Une transaction
# touchant trois adresses de la meme entite produisait trois alertes ; elle
# produit desormais une alerte, rattachee a un dossier.
COLL_DOSSIERS = "dossiers"
# Transactions conservees : uniquement celles qui touchent la liste surveillee.
# Tout garder representerait environ 640 Mo par jour — le disque ne le permet pas,
# et la phase 3 n'a besoin que des transactions rattachees au graphe de taint.
COLL_TX_RETENUES = "tx_retenues"
COLL_METRIQUES = "metriques_flux"

# ==========================================================================
# PHASE 3 — graphe et propagation de la contamination
# ==========================================================================

# Historique deja telecharge. Une adresse gelee ne bouge plus : conserver ses
# transactions evite de repayer vingt minutes de reseau a chaque execution.
COLL_CACHE_HISTORIQUE = "cache_historique"
COLL_CONTAMINATIONS = "contaminations"
COLL_GRAPHE_RUNS = "graphe_runs"

# --- Neo4j ------------------------------------------------------------------
NEO4J_URI = os.getenv("NEO4J_URI", "bolt://neo4j:7687")
NEO4J_USER = os.getenv("NEO4J_USER", "neo4j")
# Mot de passe d'un service qui n'ecoute que sur la boucle locale, dans un
# reseau Docker prive, et qui ne contient aucune donnee personnelle. Neo4j
# refuse de demarrer sans authentification : ce n'est donc pas un secret qu'on
# choisit d'ecrire, c'est une contrainte de l'outil. Voir DECISIONS.md.
NEO4J_PASSWORD = os.getenv("NEO4J_PASSWORD", "sanctions-radar-local")

# --- Parametres de propagation ---------------------------------------------
# Nombre de sauts par defaut. Mesure : 3 sauts couvrent ~2 900 adresses en
# exploration aveugle, soit 3,1 h d'appels reseau. Le parcours guide par la
# valeur contaminee ramene cela a quelques minutes.
GRAPHE_SAUTS = int(os.getenv("GRAPHE_SAUTS", "3"))
# Adresses poursuivies a chaque saut, les plus contaminees d'abord.
GRAPHE_PLAFOND_PAR_SAUT = int(os.getenv("GRAPHE_PLAFOND_PAR_SAUT", "60"))
# Part en deca de laquelle on cesse de propager : sous 0,1 %, ce n'est plus une
# piste d'enquete mais du bruit.
GRAPHE_SEUIL = float(os.getenv("GRAPHE_SEUIL", "0.001"))
# Adresses sanctionnees utilisees comme point de depart. Toutes n'ont pas
# d'historique ; on part des plus actives.
GRAPHE_SEMENCES_MAX = int(os.getenv("GRAPHE_SEMENCES_MAX", "8"))
# Pause entre deux appels reseau. blockstream.info n'impose pas de quota, mais
# marteler une API publique gratuite serait discourtois.
GRAPHE_PAUSE_S = float(os.getenv("GRAPHE_PAUSE_S", "0.3"))
CACHE_HISTORIQUE_JOURS = int(os.getenv("CACHE_HISTORIQUE_JOURS", "7"))

# --- Rejeu d'historique -----------------------------------------------------
# Sert a rendre l'alerte demontrable : les adresses sanctionnees sont gelees ou
# abandonnees, elles n'emettent quasiment plus rien en direct. On rejoue donc
# leurs vraies transactions passees. Verifie le 29/07/2026 : reponse en 0,63 s.
MEMPOOL_API = os.getenv("MEMPOOL_API", "https://mempool.space/api")
# Source de repli. Constat du 30/07/2026 : mempool.space a cesse de repondre
# (delai depasse a 30 s) alors que blockchain.info repondait en 1 s et que le
# flux Bitcoin tournait normalement. Une demonstration qui depend d'une seule
# API gratuite est une demonstration qui ne se tiendra pas le jour venu.
BLOCKCHAIN_INFO_API = os.getenv("BLOCKCHAIN_INFO_API", "https://blockchain.info")
# Instances publiques de l'API Esplora (projet Blockstream). Mesure du
# 30/07/2026 : blockstream.info a servi 25 appels sur 25 sans refus, mediane
# 2,88 s, alors que mempool.space etait injoignable et que blockchain.info nous
# avait bannis 24 h (429, Retry-After 86340). Quatre sources valent mieux
# qu'une : c'est la difference entre une demonstration et un ecran fige.
BLOCKSTREAM_API = os.getenv("BLOCKSTREAM_API", "https://blockstream.info/api")
BTCSCAN_API = os.getenv("BTCSCAN_API", "https://btcscan.org/api")


@dataclass(frozen=True)
class MongoSettings:
    uri: str
    database: str


def mongo_settings() -> MongoSettings:
    """Valide la configuration Mongo au moment ou on en a besoin."""
    if not MONGO_URI:
        raise ValueError(
            "MONGO_URI est vide. Definissez-la dans l'environnement "
            "(voir docker-compose.yml) avant de lancer l'ingestion."
        )
    if not MONGO_DB:
        raise ValueError("MONGO_DB est vide.")
    return MongoSettings(uri=MONGO_URI, database=MONGO_DB)
