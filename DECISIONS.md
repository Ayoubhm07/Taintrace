# Décisions d'architecture

Chaque entrée dit **ce qu'on a choisi**, **ce qu'on a écarté**, et **pourquoi**.
Une décision qu'on ne sait pas défendre en cinq lignes est une décision qu'on
n'aurait pas dû prendre.

---

## D1 — Lire la liste OFAC en XML, pas en CSV

**Choix.** La source OFAC est `sdn.xml` (28,77 Mo), pas `sdn.csv` (5,62 Mo).

**Écarté.** Le CSV, qui est pourtant le fichier que tout le monde utilise.

**Pourquoi.** Le CSV ne possède pas de colonne pour les adresses crypto : elles
sont concaténées dans le champ de texte libre `Remarks` — **et ce champ est
coupé net à 1 000 caractères**. Mesuré le 30/07/2026 : 19 entités atteignent
exactement cette limite, 11 adresses sont tranchées en plein milieu. Les entités
concernées sont exactement les plus importantes du sujet, celles qui cumulent
des dizaines d'adresses : HYDRA MARKET, BLENDER.IO, GARANTEX, CHATEX, SUEX.
La coupure ne fait pas perdre une adresse par entité, elle fait perdre tout ce
qui suit le millième caractère.

| Mesure du 30/07/2026 | CSV | XML |
|---|---|---|
| Mentions « Digital Currency Address » | 463 | **963** |
| Portefeuilles retenus après contrôle | 445 | **957** |
| Dont Bitcoin | 242 | **522** |
| Adresses dans un champ structuré | non | oui |

**Ce qui casse si on l'enlève.** On rend un système de criblage qui ignore plus
de la moitié des adresses qu'il prétend surveiller. Coût du changement :
23 Mo de plus par jour.

**Comment on l'a su.** Par la vérification de somme de contrôle (D3) : des
adresses Bitcoin publiées par OFAC échouaient au contrôle. On a cherché
pourquoi au lieu de les jeter.

---

## D2 — Consommer la collection `sanctions` d'OpenSanctions, pas `default`

**Choix.** `https://data.opensanctions.org/datasets/latest/sanctions/entities.ftm.json`

**Écarté.** La collection `default` mentionnée dans le brief.

**Pourquoi.** `default` agrège 4 395 061 entités : les sanctions, mais aussi les
personnes politiquement exposées, les registres d'entreprises et des listes de
veille. Or être une personne politiquement exposée **n'est pas** être sanctionné.
Cribler un paiement contre un élu étranger produirait un faux positif par
construction, dans un produit qui s'appelle *Sanctions* Radar.

| Mesure du 29/07/2026 | `default` | `sanctions` |
|---|---|---|
| Entités | 4 395 061 | 291 385 |
| `entities.ftm.json` | 2 655 Mo | **350 Mo** |
| `statements.csv` | 10 062 Mo | sans objet |

**Ce qui casse si on l'enlève.** Le taux de faux positifs devient inexploitable,
et le fichier de 10,5 Go ne tient de toute façon pas sur la machine.

---

## D3 — Vérifier la somme de contrôle des adresses, même quand la source les déclare

**Choix.** Deux questions distinctes, deux règles distinctes :
« sur quelle chaîne ? » → la source déclare, elle fait foi ;
« cette adresse existe-t-elle ? » → la somme de contrôle décide, pas la source.

**Écarté.** La règle simple « la source fait foi », qui semblait raisonnable.

**Pourquoi.** Elle court-circuitait la vérification : une adresse Bitcoin mal
saisie entrait dans la liste de criblage au seul motif qu'OFAC avait écrit
« XBT » à côté. Elle n'aurait jamais correspondu à quoi que ce soit sur la
chaîne — un faux négatif silencieux, invisible aux tests fonctionnels. C'est un
test unitaire qui a révélé le défaut, avant la mise en service.

**Nuance assumée.** Certaines familles d'adresses ne sont pas vérifiables par ce
module (Solana, XRP, le format CashAddr de Bitcoin Cash). Les refuser ferait
perdre de vraies adresses sanctionnées. On les accepte, marquées
`address_validated=False`, pour qu'un analyste puisse faire la différence.
Mesure : 11 adresses sur 957.

---

## D4 — Ne signaler une incohérence que quand c'en est vraiment une

**Choix.** Une table des chaînes dont les adresses sont **indiscernables**, et
une table des jetons hébergés.

**Écarté.** Comparer bêtement la devise déclarée et le format détecté.

**Pourquoi.** La règle naïve levait 12 alertes sur 957 portefeuilles, dont 11
décrivaient des faits parfaitement normaux : Bitcoin Cash et Bitcoin SV ont
forké Bitcoin et gardent son format ; Ethereum Classic reprend le format
`0x` ; Verge et Dogecoin partagent l'octet de version `0x1E` ; et l'USDT circule
sur Bitcoin via le protocole Omni, donc une adresse Bitcoin étiquetée « USDT »
est correcte. Après correction : **1 alerte sur 957**, et celle-là mérite
qu'on la regarde.

**Ce qui casse si on l'enlève.** Un signal qui crie pour rien est un signal
qu'un analyste cesse de lire. C'est le mécanisme même par lequel les systèmes de
conformité deviennent inutiles.

---

## D5 — Reprise de téléchargement par en-tête `Range`

**Choix.** Le lecteur HTTP mémorise les octets déjà lus et redemande la suite
après une coupure.

**Écarté.** Un simple `urlopen()` avec les réessais d'Airflow pour seul filet.

**Pourquoi.** Mesure du 29/07/2026 sur la machine cible : le flux OpenSanctions
(350,3 Mo) a décroché une fois, à 252,7 Mo, sur un délai de lecture dépassé.
Sans reprise, la tâche repart de zéro et reconsomme quatre minutes de réseau à
chaque tentative. Le serveur d'OpenSanctions répond bien `206 Partial Content` —
vérifié, pas supposé.

**Garde-fou.** Si le serveur ignore l'en-tête `Range` et renvoie `200`, on
échoue franchement plutôt que de recoller deux morceaux qui se chevauchent : une
liste de sanctions silencieusement corrompue est pire qu'un DAG en échec.

---

## D6 — Ne jamais poser le flux de 350 Mo sur le disque

**Choix.** On traverse le flux une fois, on ne garde que les ~2 700 entités
`CryptoWallet`, soit moins de 1 Mo.

**Écarté.** Télécharger le fichier, puis le parser.

**Pourquoi.** La machine avait 13 Go libres au démarrage du projet. Poser 350 Mo
par jour pour n'en garder que 0,3 % est un gaspillage qui, à l'échelle du
projet, devient un incident d'exploitation. Le corollaire : pas de Spark. Les
données utiles tiennent dans un dictionnaire Python.

---

## D7 — MongoDB pour le métier, PostgreSQL seulement pour Airflow

**Choix.** Deux bases. Mongo porte le bronze et le silver, Postgres ne porte que
les métadonnées d'Airflow.

**Écarté.** Tout mettre dans le Postgres déjà présent, pour économiser un
conteneur.

**Pourquoi.** Deux raisons, l'une technique, l'autre d'exploitation.
Technique : la couche bronze stocke la donnée **telle que la source la publie**,
et les deux sources ont des structures qui n'ont rien à voir (XML imbriqué chez
OFAC, JSON FollowTheMoney chez OpenSanctions) — et le format des transactions
Bitcoin qui arrivera en phase 2 est lui aussi imbriqué et changeant. Maintenir un
schéma relationnel pour du JSON brut serait travailler contre l'outil.
Exploitation : mutualiser la base métier avec la base de métadonnées d'Airflow
signifie qu'un `airflow db reset` — commande courante en développement —
détruirait les données métier.

---

## D8 — Airflow, malgré son poids

**Choix.** Airflow 2.10.5 en `LocalExecutor`, avec Postgres.

**Écarté.** Le Planificateur de tâches Windows, ou un `cron` dans un conteneur.
Écarté aussi : Celery, Redis, Flower.

**Pourquoi.** Un `cron` lance une commande et oublie. Ce qu'Airflow apporte ici,
et qu'on utilise vraiment : le **suivi d'exécution** (quelle source a échoué,
quand, avec quel message), le **rejeu d'une journée précise** après correction
d'un parseur, et les **réessais avec attente croissante** — dont D5 démontre la
nécessité. Le prix est un conteneur de 1,5 Go et environ 2 Go de mémoire.

**Ce qu'on refuse.** Celery et Redis n'apportent rien sur une machine unique :
ils existent pour distribuer des tâches entre plusieurs ordinateurs. Il n'y en a
qu'un.

---

## D9 — Ni Kafka ni Neo4j en phase 1

**Choix.** Quatre services : Mongo, Postgres, Airflow (ordonnanceur + interface).

**Écarté.** Monter tout de suite l'architecture cible complète.

**Pourquoi.** Une liste d'adresses est un **ensemble**, pas un graphe : Neo4j
n'a rien à relier tant qu'il n'y a pas de transactions. Et Kafka n'a rien à
transporter tant qu'aucun flux ne tourne. Les ajouter maintenant reviendrait à
occuper 1,5 Go de mémoire pour afficher deux conteneurs de plus dans la
soutenance.

**Quand ils arrivent.** Kafka en phase 2, avec le flux Bitcoin — et pour une
raison précise : lorsque le consommateur de criblage tombe, le flux continue
d'arriver et rien n'est perdu, on relit le décalage. Une file en mémoire perdrait
tout. Neo4j en phase 3, avec le graphe des transactions.

---

## D10 — Idempotence par index unique **et** opérateurs d'écriture

**Choix.** Un index unique sur `(chain, address)`, plus des écritures
`$setOnInsert` / `$addToSet`.

**Écarté.** Vider la collection puis tout réinsérer à chaque exécution.

**Pourquoi.** Vider ferait perdre `first_seen`, donc l'historique — et
l'historique est ce qui permet de détecter les **radiations** : une adresse dont
le `last_seen` cesse d'avancer est une adresse que l'autorité a retirée de sa
liste. On obtient cette détection sans machinerie supplémentaire.
Les deux garde-fous sont complémentaires : l'index empêche le doublon même si le
code se trompe, les opérateurs rendent le rejeu inoffensif.

---

## D11 — Aucun mot de passe dans le dépôt, et aucun faux-semblant

**Choix.** MongoDB sans authentification, PostgreSQL avec des identifiants
visibles, les deux publiés **uniquement sur `127.0.0.1`**. La clé de chiffrement
d'Airflow est laissée **vide**.

**Écarté.** Committer des identifiants « pour que ça marche », ou monter un
gestionnaire de secrets pour un projet mono-machine.

**Pourquoi.** Le port PostgreSQL n'est pas publié du tout ; Mongo et l'interface
Airflow n'écoutent que la boucle locale. Ces identifiants ne protègent donc rien
d'accessible : ce ne sont pas des secrets, et les présenter comme tels serait
trompeur. Quant à la clé Fernet, elle ne sert qu'à chiffrer les connexions
stockées par Airflow — ce projet n'en enregistre aucune. Committer une clé
donnerait l'illusion d'une protection ; la laisser vide est honnête, et `.env`
permet d'en fournir une si l'on ajoute des identifiants.

---

## D12 — Faire confiance au magasin de racines de Mozilla, pas à celui de l'image

**Choix.** Le paquet `certifi` fournit les autorités de certification.

**Écarté.** Le magasin du système d'exploitation de l'image Debian. Écarté
aussi, et fermement : désactiver la vérification TLS.

**Pourquoi.** Constaté au premier lancement dans le conteneur : le
téléchargement OFAC fonctionnait sur la machine et échouait dans Docker. La
chaîne de `treasury.gov` est
`ofac.treas.gov ← Entrust OV TLS Issuing RSA CA 2 ← Sectigo Public Server
Authentication Root R46`. Cette racine est récente — Windows la reçoit par mise
à jour automatique, l'image Debian embarque un instantané figé de 140 racines
qui ne la contient pas. `certifi` distribue le magasin de Mozilla, versionné
dans `requirements.txt`. La vérification reste entière : on ne désactive rien,
on met à jour la liste des autorités de confiance.

---

## D13 — Ne pas réessayer ce qui ne peut pas guérir

**Choix.** Le lecteur HTTP distingue les pannes passagères des erreurs
définitives. Les secondes échouent à la première tentative.

**Écarté.** Réessayer toute erreur avec attente croissante, ce que faisait la
première version.

**Pourquoi.** L'incident TLS ci-dessus a été réessayé **13 fois**, soit trois
minutes perdues sur une cause qui était définitive dès la première tentative —
et l'empilement d'exceptions noyait le vrai message dans la pile d'appels. Sont
désormais définitifs : un certificat non vérifiable et tout code HTTP 4xx sauf
408, 425 et 429. Restent passagers : les délais dépassés, les coupures de
connexion et les codes 5xx.

---

## D14 — Garder OFAC en source directe, bien qu'elle n'apporte aucune adresse de plus

**Choix.** Les deux sources sont lues séparément, chaque jour.

**Écarté.** Ne lire qu'OpenSanctions, et supprimer le parseur OFAC.

**Le fait gênant, mesuré.** OpenSanctions contient **100 %** des adresses
publiées par le Trésor américain : sur 1 577 portefeuilles en base, 957 sont
cités par les deux sources, 620 par OpenSanctions seule, et **0 par OFAC seule**.
Les 620 viennent d'ailleurs : 614 du ministère de la Défense israélien, 6 du
Trésor français. Supprimer le parseur OFAC ne ferait donc perdre aucune adresse
aujourd'hui, et économiserait 29 Mo par jour et 200 lignes de code.

**Pourquoi on le garde quand même.** Trois raisons, par ordre de force.
D'abord, le produit est défini comme un criblage contre les listes de l'OFAC :
lire la source primaire n'est pas une optimisation, c'est l'énoncé.
Ensuite, la fraîcheur : OpenSanctions moissonne périodiquement, le Trésor publie
en direct. Enfin, la détection de panne : si le moissonneur OFAC d'OpenSanctions
se casse, on perdrait 957 adresses **en silence**. Les lire séparément donne un
nombre à comparer.

**Ce qui casse si on l'enlève.** Un système de criblage de sanctions dépendrait
d'un agrégateur tiers unique pour la chose même qui justifie son existence.

---

## D15 — Une seule construction d'image, portée par un seul service

**Choix.** Les trois services Airflow partagent l'image nommée
`sanctions-radar/airflow:1.0`. La directive `build` n'est déclarée que sur
`airflow-init`.

**Écarté.** Deux tentatives, toutes deux corrigées après essai.

**Pourquoi.** Sans nom d'image, Compose en construit une par service : trois
images aux couches identiques. En nommant l'image dans le bloc partagé, les
trois services héritaient aussi de `build` — et Compose lançait trois
constructions **en parallèle** qui tentaient d'exporter le même nom, ce qui
échoue sur `image already exists`. Le démarrage à froid était cassé.

En ne laissant `build` que sur `airflow-init`, qui démarre avant les deux
autres, l'image est construite une fois et prête quand ils en ont besoin.

**Ce qui casse si on l'enlève.** La promesse « une seule commande » — vérifiée
en repartant de zéro : `docker compose up -d` rend la main en 62 s, une seule
image de 2,17 Go.

---

## D16 — Ports hôte décalés : 27018 et 8081

**Choix.** MongoDB sur 27018, Airflow sur 8081, tous deux configurables.

**Écarté.** Les ports habituels 27017 et 8080.

**Pourquoi.** Constaté au premier démarrage sur la machine cible : un `mongod`
natif occupait déjà 27017 et l'écouteur Oracle occupait 8080. `docker compose
up` échouait. Un projet qui exige d'arrêter les services de la machine avant de
démarrer ne tient pas la promesse « une seule commande ». À l'intérieur du
réseau Docker, les ports restent standards.

---

# Phase 2 — chaîne temps réel

## D17 — Kafka, malgré 3 transactions par seconde

**Choix.** Un courtier Kafka en mode KRaft, un seul sujet `tx.raw`, une seule
partition, 6 heures de rétention.

**Écarté.** Une `queue.Queue` Python entre le lecteur WebSocket et le criblage,
dans un seul processus.

**Pourquoi.** Le débit ne justifie rien : 3 tx/s, quand Kafka en encaisse un
million. Il faut le dire avant qu'un jury ne le fasse remarquer. Kafka répond à
deux besoins précis, tous deux **mesurés** :

1. **Découplage.** Épreuve menée : le consommateur arrêté 90 secondes pendant
   que le producteur continue. Au redémarrage, `LAG 0` — les 90 secondes de
   transactions ont été rattrapées à 19 tx/s. Avec une file en mémoire, elles
   auraient disparu.
2. **Rejeu.** Deux exécutions successives de la démonstration produisent
   exactement 49 alertes. Un nouveau `group.id` relit le même segment.

**Ce qui casse si on l'enlève.** Toute panne du criblage devient une perte de
données, et la démonstration cesse d'être reproductible.

**Ce qu'on n'a pas pris.** Zookeeper (supprimé depuis Kafka 3.3), plusieurs
partitions (aucun gain à un seul consommateur, et perte de l'ordre global),
la compression (à 5 Ko/s elle ne résout rien).

---

## D18 — Le statut de confirmation suit la transaction, il n'est pas deviné

**Choix.** Chaque alerte porte `statut_confirmation`, transporté par le message :
`non_confirmee` pour le flux direct, `confirmee` pour le rejeu.

**Écarté.** Une constante `non_confirmee` posée à l'écriture, ce qui était la
première version.

**Pourquoi.** Le flux direct vient du **mempool** : ces transactions ne sont pas
dans un bloc et certaines n'y seront jamais (remplacement par frais supérieurs,
expiration). Alerter sur un paiement qui n'a pas eu lieu est un faux positif.
Les transactions rejouées, elles, sont dans la blockchain depuis des années.

Le défaut a été vu sur la démonstration : 49 alertes issues d'un historique
confirmé étaient toutes étiquetées « non confirmée ». Dans un système de
conformité, une donnée étiquetée à l'envers est inexploitable — un analyste ne
peut pas distinguer ce qui est acquis de ce qui est incertain.

---

## D19 — Deux latences p95, publiées côte à côte

**Choix.** `latence_p95_ms` sur les 5 000 dernières transactions, et
`latence_p95_recente_ms` sur les 60 dernières secondes.

**Écarté.** Un seul p95, sur une fenêtre de 5 000 échantillons.

**Pourquoi.** Constat en conditions réelles. Après une panne de 90 secondes, les
messages rattrapés affichent 80 à 120 secondes de latence — c'est **exact**, ils
ont réellement attendu. Mais à 5 tx/s, la fenêtre de 5 000 échantillons couvre
seize minutes : le p95 continuait d'annoncer 80 secondes alors que le système
traitait en 57 ms.

Le chiffre n'était pas faux, il répondait à une autre question. Le premier
montre qu'un incident a eu lieu, le second l'état courant. Les confondre ferait
conclure à un système lent.

**Ce qui casse si on l'enlève.** La métrique la plus visible du projet devient
trompeuse pendant un quart d'heure après chaque incident.

---

## D20 — Une image Python nue pour les services de flux

**Choix.** Une image `python:3.11-slim` dédiée — **240 Mo** — pour le producteur
et le consommateur.

**Écarté.** Réutiliser l'image Airflow, déjà construite.

**Pourquoi.** L'image Airflow pèse 2,17 Go et embarque un ordonnanceur, un
serveur web et plus de deux cents dépendances. Le producteur et le consommateur
sont deux boucles de moins de deux cents lignes. Mesuré en fonctionnement :
**16 Mo et 21 Mo de mémoire** respectivement, contre 581 et 838 Mo pour les
services Airflow. Sur une machine qui fait déjà tourner Kafka, MongoDB,
PostgreSQL et Airflow, l'écart n'est pas cosmétique.

Le coût est de 240 Mo de disque supplémentaires ; le gain est un démarrage en
une seconde au lieu de vingt et une surface d'attaque réduite pour deux services
qui parlent au réseau public.

---

## D21 — Le rejeu d'historique, plutôt qu'une démonstration qui ne montre rien

**Choix.** Un injecteur qui republie dans Kafka de **vraies transactions
confirmées** d'adresses réellement sanctionnées, récupérées via mempool.space,
marquées `origine: "rejeu"`.

**Écarté.** Attendre qu'une alerte se déclenche sur le flux direct. Écarté
aussi : fabriquer de fausses transactions.

**Pourquoi.** 568 adresses surveillées, ~400 000 transactions Bitcoin par jour,
et ces adresses sont gelées ou abandonnées — c'est l'effet même d'une sanction.
La probabilité d'une alerte en direct pendant une soutenance est proche de zéro.
Une plateforme qu'on ne peut pas voir alerter ne démontre rien.

Fabriquer des transactions aurait été plus simple et malhonnête. Les
transactions rejouées sont dans la blockchain : `c326d6af…` touche trois
adresses de l'entité *Xiaobing YAN* pour 2,56 BTC au total, et le criblage l'a
trouvée seul.

**Ce qui garantit l'honnêteté.** Le marqueur `origine` en base, et le compteur
du script qui sépare explicitement « issues du flux direct » et « issues du
rejeu ».

---

## D22 — Rechargement périodique de la liste surveillée

**Choix.** Le consommateur relit la liste depuis MongoDB toutes les 300 secondes
et journalise chaque changement.

**Écarté.** Un chargement unique au démarrage. Écarté aussi : une lecture en
base à chaque transaction.

**Pourquoi.** Les deux extrêmes sont mauvais. Charger une seule fois : Airflow
met la liste à jour chaque nuit, un consommateur démarré le lundi criblerait
encore la liste du lundi le vendredi. Lire à chaque transaction : on perd le
bénéfice de l'ensemble en mémoire, qui est précisément ce qui rend le criblage
à temps constant.

300 secondes bornent le retard à cinq minutes sur une liste qui change une fois
par jour. Le journal affiche `+n, -m` à chaque évolution : c'est ainsi qu'on
voit une nouvelle désignation entrer en vigueur.

---

## D23 — Ne conserver que les transactions qui déclenchent une alerte

**Choix.** La collection `tx_retenues` ne reçoit que les transactions touchant
la liste surveillée.

**Écarté.** Conserver toutes les transactions observées, pour constituer le
graphe de la phase 3.

**Pourquoi.** À 3 tx/s et 1 654 octets par message, tout garder représente
environ 640 Mo par jour. La machine dispose de 11 Go libres : le disque serait
plein en deux semaines. Et la phase 3 n'a besoin que des transactions rattachées
au graphe de contamination, pas du mempool mondial.

**Ce qui casse si on l'enlève.** Rien à court terme — et le disque à moyen terme.

---

## D25 — Deux sources d'historique, et un échec rapide

**Choix.** Le rejeu essaie `mempool.space`, puis bascule sur
`blockchain.info/rawaddr`. Délai ramené à 15 secondes, abandon après trois
échecs consécutifs, message nommant la source en cause.

**Écarté.** Une source unique avec 45 secondes de délai — la première version.

**Pourquoi.** L'incident s'est produit pendant la vérification finale, ce qui
est la meilleure démonstration possible du risque. `mempool.space` a cessé de
répondre alors que le flux Bitcoin tournait normalement (5,33 tx/s, aucune
reconnexion) et que `blockchain.info` répondait en 1 seconde : ni le réseau de
la machine, ni une panne générale.

Sans repli ni échec rapide, le rejeu parcourait 72 adresses candidates à
45 secondes de délai chacune — **54 minutes de blocage silencieux**. Le jour
d'une soutenance, c'est une démonstration qui ne démarre jamais et personne ne
sait pourquoi.

**Vérifié.** Démonstration relancée avec `mempool.space` toujours en panne :
bascule automatique sur `blockchain.info`, **49 alertes — exactement le même
résultat** qu'avec la source primaire.

**Bénéfice secondaire.** `rawaddr` publie déjà le format du flux direct : le
repli n'a demandé aucune traduction, seulement le calcul de l'état de
confirmation à partir de la hauteur de bloc.

---

## D24 — Le contrôle de santé regarde si la boucle avance, pas si elle existe

**Choix.** Le producteur et le consommateur touchent un fichier à chaque tour de
boucle. Le contrôle Docker mesure l'âge de ce fichier, seuil 120 secondes.

**Écarté.** Aucun contrôle de santé — l'état initial, où les deux services
affichaient `Up` sans plus de précision. Écarté aussi : un contrôle vérifiant
que le processus répond, ce que Docker sait déjà faire.

**Pourquoi.** Docker redémarre un conteneur qui meurt. Il ne sait rien d'une
boucle bloquée sur une lecture qui ne rend jamais la main : elle affiche `Up`
exactement comme une boucle saine. C'est le mode de panne le plus pénible à
diagnostiquer, parce que tout a l'air normal.

Le seuil de 120 secondes est calibré sur une mesure : l'écart médian entre deux
transactions est de 511 ms, 1 029 ms au 95ᵉ centile. Le contrôle ne peut pas se
déclencher à tort. Le consommateur bat également quand aucun message n'arrive,
ce qui distingue « rien à faire » de « bloqué ».

**Ce qui casse si on l'enlève.** Un blocage silencieux passe inaperçu jusqu'à ce
que quelqu'un remarque que les alertes ont cessé.

---

---

# Phase 3 — graphe et contamination

## D26 — La règle du *haircut*, parce qu'elle conserve la valeur

**Choix.** À chaque transaction, toutes les sorties héritent de la même part
sale : `part = Σ(valeurᵢ × partᵢ) / Σ valeurᵢ`.

**Écarté.** Le *poison* (une entrée sale ⇒ toutes les sorties 100 % sales) et
le FIFO (doctrine britannique *Clayton's case*).

**Pourquoi.** Le haircut est la seule règle qui **conserve la valeur sale** :
un bitcoin sale entre, un bitcoin sale sort. Le poison en fabriquerait dix — un
bitcoin sale mélangé à neuf propres produirait dix bitcoins sales, ce qui n'a
aucun sens comptable et sur-signale massivement. Le FIFO exige un ordonnancement
des UTXO que la blockchain ne fournit pas.

Ce n'est pas une préférence esthétique : la conservation est **testée**
(`test_taint.py::TestConservationDeLaValeur`), avec une contre-épreuve
explicite montrant ce que le poison produirait.

**Ce qui casse si on l'enlève.** Les alertes deviennent inexploitables : un
service d'échange ayant reçu 0,001 BTC d'une adresse gelée apparaîtrait
contaminé à 100 %, et aucun analyste ne suivrait ces pistes.

---

## D27 — Graphe biparti Adresse → Transaction → Adresse

**Choix.** La transaction est un nœud à part entière.

**Écarté.** Une arête directe `(:Adresse)-[:TRANSFERE {montant}]->(:Adresse)`,
plus compacte et plus simple à interroger.

**Pourquoi.** Une transaction Bitcoin prend *n* entrées et produit *m* sorties,
et **rien dans le protocole ne dit quelle entrée a financé quelle sortie**. Les
fonds sont mélangés dans un pot commun. Une arête directe entre deux adresses
inventerait une attribution qui n'existe pas — et cette invention se
propagerait ensuite dans tout le calcul de contamination.

Le modèle biparti rend aussi le haircut naturel : on raisonne sur le pot
commun, pas sur des paires.

**Coût assumé.** Traverser un saut coûte deux arêtes, ce qui double la longueur
des chemins Cypher (`*1..6` pour 3 sauts).

---

## D28 — Neo4j pour la preuve, Python pour le calcul

**Choix.** Neo4j stocke le graphe et répond aux requêtes de chemin.
L'algorithme de contamination est une fonction Python pure.

**Écarté.** Calculer la contamination en Cypher, ce qui aurait « justifié »
Neo4j plus franchement. Écarté aussi : se passer de Neo4j et tout faire en
Python avec MongoDB (`$graphLookup` existe).

**Pourquoi.** La contamination est une agrégation pondérée par la valeur avec
un maximum sur les chemins : Cypher l'exprime mal et la teste encore plus mal.
En Python pur, elle est couverte par **28 tests** sur des graphes écrits à la
main dont chaque résultat est calculable de tête.

Neo4j gagne sa place sur trois apports qu'aucune autre brique ne donne :
les **requêtes de chemin à longueur variable** (qui produisent la pièce à
conviction — par où l'argent est passé), la **persistance** d'un graphe qui
coûte des minutes de réseau à construire, et la **visualisation** sur `:7474`.

**L'objection retenue.** MongoDB sait faire du `$graphLookup`. Mais il ne sait
pas dessiner, et le graphe biparti s'y exprime péniblement.

---

## D29 — Exploration guidée par la valeur contaminée

**Choix.** À chaque saut, on propage la contamination sur ce qu'on connaît,
puis on ne poursuit que les *n* adresses portant le plus de valeur contaminée.

**Écarté.** Un parcours en largeur classique, qui explore tout.

**Pourquoi.** Mesures du 30/07/2026 : facteur de branchement de **9,5**, débit
soutenable de 0,26 appel/s. Une exploration aveugle à 3 sauts touche
~2 888 adresses, soit **3,1 heures** d'appels réseau — hors de portée d'une
démonstration, et inutile : la plupart de ces adresses ne reçoivent que
quelques milliers de satoshis contaminés.

Ce n'est pas une optimisation greffée après coup, c'est **la question métier
elle-même** : un enquêteur suit l'argent, il ne suit pas des adresses au
hasard. Conséquence directe et défendable : ce qu'on abandonne au plafond est
toujours ce qui porte le moins d'argent sale.

**Mesuré.** 3 sauts, 5 graines, plafond 25 : **135 secondes**, 499
transactions, 6 071 adresses, 458 contaminées.

**Ce qui casse si on l'enlève.** La démonstration passe de 2 minutes à 3 heures.

---

## D30 — Le maximum sur les chemins, et un seuil de coupure

**Choix.** Une adresse atteinte par plusieurs chemins retient la part **la plus
forte**. En dessous de 0,1 %, on cesse de propager.

**Écarté.** La moyenne pondérée par la valeur reçue. Écarté aussi : aucun seuil.

**Pourquoi le maximum.** Un analyste conformité cherche le **lien le plus
fort** avec l'entité sanctionnée, pas une moyenne qui le diluerait. Comme le
haircut ne fait que décroître le long d'un chemin, ce maximum est le chemin le
moins dilué — la question exacte qu'on lui pose.

**Pourquoi un seuil.** Sans lui, la contamination atteint la blockchain
entière avec des parts infinitésimales. Une adresse à 0,0001 % n'est pas une
piste, c'est du bruit — et la poursuivre coûte des heures de réseau.

**Ce qu'on assume.** Aucune autorité ne publie de seuil réglementaire : 0,1 %
est un choix. Il est paramétrable (`--seuil`) et sa valeur figure dans chaque
compte rendu d'exécution, pour que personne ne le prenne pour une vérité.

---

## D31 — La co-dépense : corriger nos propres faux négatifs

**Choix.** Deux adresses figurant en entrée de la même transaction sont
déclarées appartenir au même propriétaire. Si l'une est sanctionnée, l'autre
devient une graine de propagation.

**Écarté.** Ne suivre que l'argent — l'approche des phases précédentes.

**Pourquoi.** Pour dépenser un bitcoin il faut signer avec la clé privée qui le
contrôle. Une transaction consommant des fonds de deux adresses prouve que
**les deux clés étaient dans le même portefeuille**. Ce n'est pas une
corrélation statistique, c'est une contrainte cryptographique — et c'est
l'heuristique fondatrice de l'analyse de blockchain.

**Le défaut qu'elle corrige, mesuré.** La propagation par flux d'argent manque
les adresses qu'une entité **possède** mais vers lesquelles elle n'a rien
envoyé. Constat du 31/07/2026 : **26 adresses** co-signaient avec une adresse
OFAC, dont **quatre classées à 0 % de contamination**.

| Adresse | Avant | Après | Verdict produit |
|---|---|---|---|
| `1NNX32J8prJSai3PHV3aiWs4mW9GPfNqcF` | 0,00 % | **100,00 %** | RIEN TROUVÉ → **ALERTE** |
| `1QJpBDssSJcgyLUwbeiwidSb8wqA3Xa4cW` | 0,00 % | **100,00 %** | RIEN TROUVÉ → **ALERTE** |
| `13rdxcGzgvBjZKTP2j1maALK6nkyK22Dk3` | 0,00 % | **100,00 %** | RIEN TROUVÉ → **ALERTE** |
| `1EMgX4EjinCJAJvRFBSUFtixrtaCN8fZFN` | 0,00 % | **100,00 %** | RIEN TROUVÉ → **ALERTE** |

Toutes appartiennent à *Xiaobing YAN*. C'étaient des **faux négatifs** — le pire
défaut possible pour un outil de conformité.

**Justification métier.** La règle dite « des 50 % » de l'OFAC considère qu'une
entité détenue majoritairement par une personne sanctionnée est elle-même
sanctionnée. Par analogie, une adresse dont une entité sanctionnée détient la
clé privée est de fait sous son contrôle.

**Ce qui est distingué, et pourquoi.** Ces 26 adresses portent
`meme_entite_que` et **non** `sanctionnee: true`, plus une étiquette Neo4j
distincte `:MemeEntite`. Le niveau de risque est le même ; l'affirmation ne
l'est pas. Aucune autorité ne les a publiées — c'est notre heuristique qui les
déduit, et le système ne doit pas faire dire à l'OFAC ce qu'il n'a jamais écrit.

---

## D32 — Exclure les CoinJoin du regroupement

**Choix.** Une transaction présentant au moins 3 entrées **et** au moins
3 sorties d'un montant exactement identique est écartée du regroupement par
co-dépense.

**Écarté.** Appliquer la co-dépense à toutes les transactions multi-entrées.

**Pourquoi.** Un **CoinJoin** est une transaction où des inconnus mettent
volontairement leurs fonds en commun pour brouiller les pistes. Chacun signe sa
propre entrée : les clés ne sont **pas** dans le même portefeuille. Appliquer
l'heuristique reviendrait à déclarer que des dizaines d'inconnus forment une
seule entité — et à contaminer des innocents.

C'est le seul cas où l'heuristique de co-dépense donne une réponse **fausse**,
et il fallait le traiter avant de la mettre en service. Un outil de conformité
qui contamine des tiers légitimes est pire qu'inutile.

**Mesuré.** 8 CoinJoin écartés sur la construction du 31/07/2026.

**Prudence assumée.** Le seuil est à 3 sorties égales et non 2 : un paiement et
son rendu de monnaie peuvent tomber juste par hasard. Mieux vaut exclure à tort
une transaction ordinaire du regroupement que fusionner à tort des inconnus.

---

## D33 — Une alerte par transaction, pas par adresse

**Choix.** La clé unique de la collection `alertes` passe de
`(txid, adresse, rôle)` à `txid` seul. Les adresses touchées deviennent un
tableau `correspondances` à l'intérieur du document.

**Écarté.** Une ligne par adresse — le modèle de la première version.

**Pourquoi.** Mesure du 31/07/2026 : **49 alertes pour 16 transactions réelles**,
dont une transaction en générant onze. Après recalcul avec la co-dépense, cette
même transaction `c326d6af…` touche **57 adresses** — l'ancien modèle aurait
produit **57 alertes pour un seul virement**.

Un analyste qui ouvre l'outil et voit 57 lignes pour un événement cesse de
regarder l'outil. Ce ne sont pas les alertes manquées qui tuent un dispositif de
conformité, ce sont les alertes trop nombreuses.

**Vérifié.** Même jeu de données rejoué : **49 → 16 alertes**, sans perdre une
seule correspondance — elles sont toutes dans le document.

---

## D34 — Un dossier par entité, distinct de l'alerte

**Choix.** Deux collections. `alertes` = les faits (une transaction). `dossiers`
= le travail (une entité), avec `statut`, `assigne_a`, `commentaires`,
`nb_alertes`, `valeur_exposee_satoshi` cumulée.

**Écarté.** Ne garder que les alertes et laisser l'analyste regrouper lui-même.

**Pourquoi.** Un analyste ne travaille pas sur des transactions, il travaille
sur des **affaires**. « Xiaobing YAN » est une affaire ; ses trente adresses
n'en sont que la manifestation. La clé de regroupement est donc le détenteur —
ou l'adresse quand il est inconnu, faute de mieux.

**Vérifié.** 16 alertes → **1 dossier** (`entite:xiaobing-yan`), gravité
critique, 287,65 BTC exposés, statut `nouvelle`.

**La gravité du dossier est celle de son alerte la plus grave, jamais une
moyenne.** Une affaire contenant un fait critique reste critique, même noyée
dans vingt faits mineurs.

**Ce qui casse si on l'enlève.** Impossible de répondre à « qu'avez-vous fait de
cette alerte ? » — la seule question qu'un régulateur pose vraiment.

---

## D35 — La gravité est pilotée par la valeur exposée

**Choix.** Quatre niveaux. `CRITIQUE` dès qu'une adresse **de la liste
officielle** est impliquée, quel que soit le montant. Sinon `HAUTE` au-delà de
1 BTC exposé, `MOYENNE` au-delà de 0,01 BTC, `BASSE` en dessous.

**Écarté.** Pas de gravité du tout — le modèle initial.

**Pourquoi.** Sans hiérarchie, une transaction de 600 satoshis et une de
913 bitcoins arrivent avec le même poids. L'analyste traite dans l'ordre
d'arrivée et se noie.

Le critère est la **valeur exposée** — la somme portée par les seules adresses
surveillées — et non le montant total. Une transaction de 10 BTC dont 0,001
touche une adresse gelée n'engage pas 10 BTC.

**Pourquoi `CRITIQUE` ignore le montant.** Une adresse publiée par une autorité
engage une **obligation légale**. Traiter 600 satoshis vers une adresse
sanctionnée comme mineur serait une faute de conformité, pas une optimisation.
C'est aussi ce qui distingue les 8 adresses officielles des 26 déduites par
co-dépense : même risque, mais seules les premières déclenchent `CRITIQUE`.

**Assumé.** Aucune autorité ne publie de seuil réglementaire. Ce sont des
choix ; ils sont paramétrables et figurent dans chaque alerte.

---

## D36 — Notification : une file sur disque, un crochet HTTP optionnel

**Choix.** Chaque dossier dépassant le seuil de gravité est écrit dans un
fichier `dossiers.jsonl` (une ligne par notification) **et**, si
`ALERTE_WEBHOOK` est défini, envoyé en HTTP POST.

**Écarté.** Courriel, SMS, messagerie d'entreprise — tous exigent un service
tiers, des identifiants dans le dépôt et une connexion Internet : les trois
choses que le cahier des charges interdit. Écarté aussi : ne rien faire, l'état
initial.

**Pourquoi.** Le constat était sans appel : *si personne ne regarde les
journaux, personne ne sait*. Un dispositif qui exige la consultation manuelle
d'une base n'est pas un dispositif.

Le fichier est le canal le plus robuste qui existe : il ne dépend d'aucun
service, survit à un redémarrage, et n'importe quel outil sait suivre un
fichier. C'est ainsi que les systèmes bancaires déversent leurs alertes depuis
trente ans. Le crochet HTTP, désactivé par défaut, fournit le raccordement sans
l'imposer.

**Seuil de notification.** Tout est tracé en base ; seul ce qui dépasse `haute`
réveille quelqu'un. Notifier chaque fait mineur est le plus sûr moyen de faire
ignorer les faits graves.

**Panne rencontrée et corrigée.** Le volume Docker appartenait à `root` alors
que le service tourne en utilisateur non privilégié : `Permission denied`. Le
répertoire est désormais créé et attribué dans l'image. **La gestion d'erreur a
tenu** — la notification est partie dans le journal et le criblage n'a pas
cédé, ce qui est exactement le comportement voulu.

---

# Phase 4 — l'interface

## D37 — L'arbitrage de la RÈGLE N°1 : la règle ne change pas, la fonction change

**La contradiction, nommée.** Le brief initial interdit *« un framework là où
50 lignes de Python suffisent »*. La phase 4 demande un site riche avec de la
3D. C'est une opposition frontale, et la contourner en silence serait
malhonnête.

**L'arbitrage.** La règle ne change pas. Ce qui change, c'est ce qu'on mesure.

> Pour un consommateur Kafka, le minimum est *« il traite les messages »*.
> Pour une interface de démonstration, le minimum est *« un jury comprend en
> dix minutes »*. Deux fonctions différentes, donc deux minimums différents.

Le **test**, lui, reste identique : *qu'est-ce qui devient impossible sans
cette bibliothèque ?*

| Candidat | Ce qui devient impossible sans | Verdict |
|---|---|---|
| FastAPI + uvicorn | rien — 8 routes en lecture seule tiennent dans `http.server` | ❌ rejeté |
| React / Vue / Svelte | rien — 4 écrans, état trivial | ❌ rejeté |
| Chart.js / D3 | rien — les courbes sont 50 lignes de SVG | ❌ rejeté |
| Tailwind | rien — un fichier de variables CSS suffit | ❌ rejeté |
| Polices Inter / JetBrains Mono | rien — Segoe UI et Consolas sont sur la machine, et les CDN sont interdits | ❌ rejeté |
| **Three.js** | un graphe 3D | ✅ **retenu — voir D38** |

**Le coût mesuré.**

| | |
|---|---|
| Dépendances Python ajoutées | **0** |
| Paquets npm | **0** |
| Étape de build | **aucune** |
| Image Docker supplémentaire | **0 Mo** — réutilise `sanctions-radar/streaming:1.0` |
| Premier chargement | **49,6 Ko** (HTML + CSS + JS) |
| Requête réseau sortante | **0** — imposé par en-tête `Content-Security-Policy` |

**Ce que ça coûte :** ~250 lignes de Python et ~800 lignes de JavaScript
écrites à la main. Ce code est le nôtre, il est lisible, et chaque ligne est
défendable.

---

## D38 — Three.js, vendoré et chargé à la demande

**Choix.** Three.js (675,4 Ko) est copié dans le dépôt et importé par
`import()` dynamique, uniquement au clic sur « Volume 3D ».

**Écarté.** Écrire la projection 3D à la main (~200 lignes de trigonométrie sur
`<canvas>`), ce qui était ma recommandation initiale. Écarté aussi : charger la
bibliothèque depuis un CDN.

**Pourquoi ce choix a été retenu contre ma recommandation.** Décision du
founder, prise en connaissance du coût. Un moteur éprouvé donne un rendu plus
abouti immédiatement et supporte le zoom, la rotation lissée et l'atténuation
par la profondeur sans code supplémentaire.

**Les trois conditions qui rendent ce coût acceptable :**

1. **Le plan radial 2D reste la vue par défaut.** La 3D n'est jamais le premier
   écran.
2. **Chargement à la demande.** Les 675 Ko ne sont pas dans les 49,6 Ko du
   premier rendu : ils n'entrent donc pas dans le budget de performance.
3. **200 nœuds au maximum**, sélectionnés par valeur contaminée décroissante.
   Au-delà, l'occlusion — les points qui se cachent entre eux — rend la 3D
   moins lisible que le 2D.

**Vendorage obligatoire.** Le poste peut être hors ligne le jour de la
soutenance. Le fichier est servi depuis `/vendor/`, et la politique de sécurité
du contenu (`default-src 'self'`) interdit toute origine externe : la promesse
« aucune requête sortante » est **vérifiable**, pas déclarative.

---

## D39 — Une toile neuve à chaque changement de mode

**Choix.** Le passage entre plan radial et volume 3D remplace l'élément
`<canvas>` par un neuf. Le cycle de vie est centralisé dans `app.js`.

**Écarté.** Réutiliser la même toile en effaçant son contenu — ce qui semble
naturel et ne fonctionne pas.

**Pourquoi.** Une toile HTML ne peut porter qu'**un seul type de contexte
pendant toute sa vie**. Une fois qu'on y a demandé un contexte `2d`, WebGL ne
peut plus s'y installer. Panne rencontrée le 31/07/2026 :
`Canvas has an existing context of a different type` — la 3D ne s'affichait
pas, en silence, le bouton restant actif.

J'avais anticipé le sens inverse (WebGL → 2D) mais pas celui-là. Centraliser le
remplacement dans `app.js` évite que les deux modes se marchent dessus, et le
rebranchement de l'infobulle est fait au même endroit — remplacer un élément
emporte ses écouteurs avec lui.

**Vérifié** dans un onglet neuf : WebGL 2.0 actif, programme de nuanceur lié,
tampon 842×572, **zéro erreur en console**.

---

## D40 — Délais des contrôles de santé calibrés sous charge

**Choix.** Délai porté à 20 s pour MongoDB et 25 s pour Kafka.

**Écarté.** Les valeurs initiales — 5 s et 10 s — calibrées sur une machine à
quatre services.

**Pourquoi.** `mongosh` est un programme Node : son seul démarrage prend
**4,4 s mesurées** au repos sur cette machine, et davantage pendant une
construction d'image. Le contrôle Kafka démarre une machine virtuelle Java.

Avec neuf services, ces délais cédaient par intermittence. Ce n'est pas
cosmétique : `depends_on: service_healthy` **bloquait alors le démarrage** des
services dépendants, et `docker compose up -d` échouait — une violation directe
de la *Definition of Done*. Constaté avec 45 échecs consécutifs sur MongoDB
alors que la base servait normalement ses connexions.

**La leçon.** Un contrôle de santé qui échoue sous la charge d'un démarrage est
pire qu'aucun contrôle : il transforme un pic passager en panne de déploiement.

---

## D41 — L'idempotence rendait la démonstration non rejouable

**Le défaut, signalé par le founder le 31/07/2026.** Relancer
`demo_phase2.py --rejeu` ne changeait **rien** à l'écran : 24 transactions
publiées, **zéro nouvelle alerte**.

**La cause.** L'écriture des alertes est idempotente — clé unique sur `txid`.
C'est indispensable en exploitation : Kafka livre au moins une fois, et rejouer
un message ne doit pas créer une seconde alerte. Mais le rejeu republie
**toujours les mêmes** transactions historiques. Au second passage, tout est
déjà connu, donc rien ne se crée.

**Deux besoins légitimes et opposés**, et je n'en avais servi qu'un. Le README
affirmait *« un inconnu peut rejouer la démonstration »* — **c'était faux, elle
ne fonctionnait qu'une fois**.

**Choix.** L'idempotence reste la règle. La remise à zéro devient un geste
**explicite** : `--reinitialiser`. Elle n'efface que les données de
démonstration — alertes, dossiers, transactions retenues — et laisse intactes
la liste de criblage, le graphe et les métriques.

**Écarté.** Rendre l'écriture non idempotente, ou ajouter un suffixe aléatoire
aux `txid` rejoués. Les deux auraient cassé une garantie de production pour
servir un besoin de démonstration.

**Ajouté aussi.** Quand aucune alerte nouvelle n'apparaît alors que la base en
contient déjà, le script **nomme la cause** et donne la commande — plutôt que
de laisser l'utilisateur croire à une panne.

**Vérifié.** `--reinitialiser --rejeu` : 16 alertes et 1 dossier effacés,
24 transactions publiées, **16 nouvelles alertes en 3,0 s**, dossier
*Xiaobing YAN* rouvert au statut « nouvelle ».

---

## D42 — Un dossier classé doit rester consultable

**Le défaut.** Marquer un dossier « Classée » le faisait disparaître
définitivement de l'interface. Aucun moyen de le consulter, aucun moyen de le
rouvrir. Le founder s'est retrouvé avec des alertes visibles et « Aucun dossier
ouvert » — sans explication.

**Choix.** Un filtre « Tous, y compris classés », et un message d'état qui
**nomme le nombre de dossiers classés** au lieu d'afficher un vide trompeur.

**Pourquoi ça compte au-delà de l'ergonomie.** Un outil de conformité doit
pouvoir rendre compte de ce qu'il a fermé, et pourquoi. « Nous avons classé ce
dossier » est une réponse ; « le dossier a disparu » n'en est pas une. Le cycle
de vie devient réellement réversible : classer, consulter, rouvrir.

**Vérifié** de bout en bout dans le navigateur : classement → message explicite
→ filtre → réouverture → retour dans la file de travail.

---

## Décisions différées

| Sujet | Décision | Quand |
|---|---|---|
| Amorçage du graphe par l'historique | **Livré** — voir D29 | phase 3 ✅ |
| Pondération de la contamination par la valeur | **Livré** — voir D26 | phase 3 ✅ |
| Confirmation a posteriori des alertes du mempool | Toujours ouvert : faut-il revérifier qu'une transaction alertée a bien été minée ? | phase 4 |
| Regroupement d'adresses (*clustering*) par heuristique de propriété commune | Écarté du périmètre : c'est un autre métier, et une heuristique fausse contaminerait des entités innocentes | — |
| Tableau de bord des alertes et du graphe | À faire | phase 4 |
