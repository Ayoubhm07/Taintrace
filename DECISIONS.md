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

## Décisions différées

| Sujet | Décision | Quand |
|---|---|---|
| Amorçage du graphe par l'historique | **Livré** — voir D29 | phase 3 ✅ |
| Pondération de la contamination par la valeur | **Livré** — voir D26 | phase 3 ✅ |
| Confirmation a posteriori des alertes du mempool | Toujours ouvert : faut-il revérifier qu'une transaction alertée a bien été minée ? | phase 4 |
| Regroupement d'adresses (*clustering*) par heuristique de propriété commune | Écarté du périmètre : c'est un autre métier, et une heuristique fausse contaminerait des entités innocentes | — |
| Tableau de bord des alertes et du graphe | À faire | phase 4 |
