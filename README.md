# Sanctions Radar

Plateforme de criblage des transactions Bitcoin contre les listes de sanctions
internationales.

> **État : phases 1 à 4 livrées.** Les listes sont ingérées et rafraîchies
> chaque jour ; le flux Bitcoin est consommé en direct et criblé en temps réel ;
> la contamination se propage dans le graphe sur *n* sauts ; et **une interface
> web** rend le tout utilisable — http://localhost:8090.
> Ce document ne décrit que ce qui fonctionne aujourd'hui.

---

## 1. Le problème, sans jargon

Quand un pays sanctionne une personne ou une entreprise, il lui interdit
l'accès au système financier : plus de compte en banque, plus de virement. Les
banques disposent pour cela de listes officielles de noms, qu'elles consultent
avant chaque opération.

Les cryptomonnaies compliquent cet exercice. Un paiement en bitcoin ne va pas
d'un nom à un autre, mais d'une **adresse** à une autre — une suite de
caractères comme `12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h`, que personne ne signe.
Les autorités publient donc aussi des listes d'adresses : le Trésor américain
en recense aujourd'hui 522 pour le seul Bitcoin. Vérifier qu'un paiement ne
part pas vers l'une d'elles est simple.

Le vrai problème est ailleurs. L'argent ne s'arrête pas à la première adresse :
il est reversé à une deuxième, qui le reverse à une troisième. Au bout de trois
sauts, une entreprise parfaitement honnête peut recevoir des fonds venus d'une
adresse sanctionnée sans avoir aucun moyen de le savoir. C'est ce qu'on appelle
la **contamination** : retrouver, de proche en proche, les bénéficiaires
indirects. C'est le métier de sociétés comme Chainalysis — à ceci près qu'ici,
toutes les données sont publiques et gratuites.

Ce projet construit cette chaîne, par étapes :

| Phase | Ce qu'elle apporte | Image mentale |
|---|---|---|
| **1** | Savoir de façon fiable et à jour quelles adresses sont sanctionnées | *avoir la liste* |
| **2** | Regarder passer les transactions et alerter sur celles qui touchent la liste | *tenir la porte* |
| **3** | Remonter la chaîne des reversements pour trouver les bénéficiaires indirects | *suivre l'argent* |

Les trois sont livrées. Voici, en une image, ce que la phase 3 produit — une
chaîne réelle, mesurée le 30/07/2026 :

```
1Kuf2Rd8mDyAViwBozGTNYnvWL8uYFrkVo   [Xiaobing YAN, programme SDNTK]   100,00 %
        │  transaction 740d93d8…
        ▼
1CHc8vfaE27QdVB57kniJh4oU4erieVrK8                                     100,00 %
        │  transaction 5a78ae09…
        ▼
1AeFq5RbXiY1vsRqZjcF7fVodCxXwmDcMX                                      11,31 %
        │  transaction 6bafcb3f…
        ▼
1M4wAEiCSDuQLAyqYSn3JwGev41gN7Q4Et            512,25 BTC reçus          11,07 %
```

La dernière adresse **ne figure sur aucune liste de sanctions**. Elle a pourtant
reçu 512 bitcoins dont 11 % remontent à une entité gelée par le Trésor
américain, à trois transactions de distance. Sans graphe ni règle de
propagation, elle est invisible.

---

## 2. Démarrer

### Ce qu'il faut

Docker Desktop, environ 5 Go d'espace disque libre, et une connexion Internet
(le rafraîchissement télécharge 380 Mo par jour).

Empreinte disque mesurée après une exécution complète :

| | |
|---|---|
| Image Airflow (l'officielle + 3 dépendances) | 2,17 Go |
| Image MongoDB | 1,19 Go |
| Image Kafka | 0,63 Go |
| Image PostgreSQL | 0,42 Go |
| Image Neo4j | 0,60 Go |
| Image des services de flux | **0,24 Go** |
| Données MongoDB (bronze + silver + alertes + graphe) | 318 Mo |
| Métadonnées Airflow | 68 Mo |
| **Total** | **≈ 5,6 Go** |

Mémoire réellement consommée par les six conteneurs, en régime établi :

| Service | Mémoire | Plafond fixé |
|---|---|---|
| airflow-webserver | 838 Mo | 2 Go |
| airflow-scheduler | 581 Mo | 3 Go |
| kafka | 446 Mo | 1 Go |
| mongo | 96 Mo | 1 Go |
| postgres | 53 Mo | 512 Mo |
| **criblage** | **21 Mo** | 512 Mo |
| **producteur** | **16 Mo** | 512 Mo |

### La commande

```bash
docker compose up -d
```

C'est tout. Aucune configuration, aucun fichier à copier, aucune tâche à
activer à la main.

Durées mesurées le 30/07/2026, en repartant de zéro (`docker compose down -v`
puis suppression de l'image) :

| Étape | Durée |
|---|---|
| `docker compose up -d` rend la main | 62 s |
| Les 4 services passent en `healthy` | ~3 min |
| Le DAG se déclenche **seul** et termine | ~2 min de plus |

Au tout premier lancement sur une machine neuve, ajoutez le temps de
téléchargement de l'image Airflow officielle (1,5 Go).

| Service | Adresse | Identifiants |
|---|---|---|
| **L'interface** | **http://localhost:8090** | aucune |
| Interface Airflow | http://localhost:8081 | `admin` / `admin` |
| **Graphe Neo4j** | **http://localhost:7474** | `neo4j` / `sanctions-radar-local` |
| MongoDB | `localhost:27018` | aucune authentification |
| Kafka | interne au réseau Docker | non exposé |

Neuf services démarrent : `mongo`, `postgres`, `kafka`, `neo4j`,
`airflow-scheduler`, `airflow-webserver`, `producteur`, `criblage` et
`interface`. Le producteur se connecte au flux Bitcoin dès le démarrage —
aucune action n'est requise.

> **Ouvrez http://localhost:8090.** C'est par là qu'on montre le projet.
> Le reste — Airflow, Neo4j — sert à l'exploitation, pas à la démonstration.

> **Ports décalés volontairement.** 27017 et 8080 sont souvent déjà occupés
> (MongoDB natif, Tomcat, écouteur Oracle). Pour les changer, copiez
> `.env.example` en `.env`.

> **Sécurité.** Les deux services n'écoutent que sur `127.0.0.1` : rien n'est
> joignable depuis le réseau. C'est ce qui permet de ne mettre aucun secret
> dans le dépôt — voir [DECISIONS.md](DECISIONS.md) § D11.

### Rejouer les démonstrations

**Phase 1 — les listes, et l'absence de doublon :**

```bash
docker compose exec airflow-scheduler python /opt/airflow/scripts/demo_phase1.py --idempotence
```

Le script exécute le pipeline complet, affiche ce qui entre réellement en base,
puis rejoue l'ingestion une seconde fois pour prouver qu'aucun doublon n'est
créé.

**Phase 2 — voir une alerte se déclencher :**

```bash
docker compose exec producteur python /app/scripts/demo_phase2.py --reinitialiser --rejeu
```

> **Pourquoi `--reinitialiser`.** Le rejeu republie toujours les **mêmes**
> transactions historiques, et l'écriture des alertes est idempotente : au
> second passage, rien n'est recréé et l'écran ne bouge pas. `--reinitialiser`
> efface les alertes et dossiers de démonstration pour repartir de zéro. La
> liste de criblage, le graphe et les métriques ne sont pas touchés.
> Voir [DECISIONS.md](DECISIONS.md) § D41.

Le script publie dans Kafka de **vraies transactions** d'adresses réellement
sanctionnées par l'OFAC, récupérées depuis la blockchain, et montre les alertes
que le criblage produit. Voir la section 6 pour ce que cette démonstration
prouve, et ce qu'elle ne prouve pas.

Pour observer l'état sans rien injecter : ajoutez `--etat`.

**Phase 3 — suivre l'argent sur *n* sauts :**

```bash
docker compose exec criblage python /app/scripts/demo_phase3.py --sauts 3
```

Le script construit le graphe depuis les adresses sanctionnées, propage la
contamination, et affiche les bénéficiaires indirects **avec la chaîne
complète de transactions qui les relie à l'entité sanctionnée**. Comptez
~135 secondes au premier passage, quelques secondes ensuite (le cache).

La profondeur est libre : `--sauts 4`, `--sauts 5`. Le seuil de coupure et le
nombre d'adresses poursuivies par saut le sont aussi (`--seuil`, `--plafond`).

### Lancer les tests

```bash
docker compose exec airflow-scheduler python -m pytest /opt/airflow/tests -q
```

Ou sur la machine, sans Docker : `python -m pytest tests -q`.

---

## 3. Le flux, de bout en bout

```
   Trésor américain                        OpenSanctions
   sdn.xml — 28,8 Mo                       entities.ftm.json — 350 Mo
          │                                        │
          │  téléchargement avec reprise sur coupure (en-tête HTTP Range)
          │  rien n'est écrit sur disque : on lit, on filtre, on oublie
          ▼                                        ▼
   ┌──────────────────────────────────────────────────────────┐
   │  BRONZE — la donnée telle que la source l'a publiée       │
   │  bronze_ofac  ·  bronze_opensanctions   (7 jours gardés)  │
   └──────────────────────────────────────────────────────────┘
          │
          │  reconnaissance du format d'adresse + somme de contrôle
          │  déduplication sur la clé (chaîne, adresse)
          ▼
   ┌──────────────────────────────────────────────────────────┐
   │  SILVER — la liste de criblage                            │
   │  silver_sanctioned_wallets                                │
   │  une ligne par adresse, quelles que soient les sources    │
   └──────────────────────────────────────────────────────────┘
          │
          ▼
   ensemble Python en mémoire → test d'appartenance en temps constant
          │
          │  Le tout piloté par Airflow, tous les jours à 03:00 UTC.
          │
══════════╪══════════════════ PHASE 2 ═══════════════════════════════════
          │
   blockchain.info (WebSocket)          mempool.space (rejeu d'historique)
   transactions non confirmées          transactions déjà confirmées
   2 à 3,6 par seconde                  d'adresses OFAC réelles
          │                                        │
          │  reconnexion automatique               │
          │  (attente doublée : 2s, 4s, 8s…)       │
          ▼                                        ▼
   ┌──────────────────────────────────────────────────────────┐
   │  KAFKA — sujet `tx.raw`, 1 partition, 6 h de rétention    │
   │  enveloppe : { recu_a, origine, statut_confirmation, tx } │
   └──────────────────────────────────────────────────────────┘
          │
          │  le producteur écrit même si le consommateur est mort
          │  le consommateur reprend à son offset : rien n'est perdu
          ▼
   ┌──────────────────────────────────────────────────────────┐
   │  CRIBLAGE — `adresse in ensemble` en temps constant       │
   │  liste rechargée toutes les 300 s (Airflow la met à jour) │
   └──────────────────────────────────────────────────────────┘
          │
          ├──────────────► alertes        (une ligne par adresse touchée)
          ├──────────────► tx_retenues    (matière première de la phase 3)
          └──────────────► metriques_flux (débit, latences, toutes les 30 s)

══════════════════════════ PHASE 3 ═══════════════════════════════════════

   adresses sanctionnées (les graines)
          │
          │  exploration guidée par la valeur contaminée,
          │  bornée par saut, mise en cache dans MongoDB
          ▼
   blockstream.info → btcscan.org → mempool.space → blockchain.info
          │                          (bascule automatique)
          ▼
   ┌──────────────────────────────────────────────────────────┐
   │  GRAPHE BIPARTI                                          │
   │  (:Adresse)-[:ALIMENTE]->(:Transaction)-[:CREDITE]->(:Adresse)
   └──────────────────────────────────────────────────────────┘
          │
          │  propagation « haircut » : part = Σ(vᵢ×pᵢ) / Σvᵢ
          │  seuil de coupure, maximum sur les chemins
          ▼
   ┌──────────────────────────────────────────────────────────┐
   │  Neo4j : chemins de preuve + visualisation :7474          │
   │  MongoDB `contaminations` : le classement des bénéficiaires│
   └──────────────────────────────────────────────────────────┘

   Piloté par Airflow, tous les lundis à 04:00 UTC.
```

### Pourquoi deux couches

**Bronze** conserve ce que la source a publié, daté du jour. Si l'on découvre
demain que le parseur rate un format d'adresse, on corrige le parseur et on
reconstruit la liste **depuis le bronze** — sans retélécharger 380 Mo, et sans
avoir perdu ce que la source disait ce jour-là. Les listes de sanctions
changent ; l'historique, lui, ne se rattrape pas.

**Silver** est la liste utilisable : une ligne par couple (chaîne, adresse),
peu importe combien de sources la citent.

---

## 4. Ce qui a été mesuré

Toutes les valeurs de cette section ont été relevées le **30/07/2026** sur la
machine cible (Windows, 23 Go de mémoire, Docker Desktop). Aucune n'est
estimée. Pour les reproduire : `python scripts/mesure_sources.py`.

### Les deux sources

| | OFAC SDN | OpenSanctions `sanctions` |
|---|---|---|
| Format | XML | JSON, une entité par ligne |
| Volume transféré | 28,77 Mo | 350,37 Mo |
| Durée de lecture et de traitement | 4,2 s | 58,3 s |
| Entités parcourues | 19 175 | 291 419 |
| Dont porteuses d'adresses | 91 | 2 706 |
| Portefeuilles retenus | 957 | 1 577 |
| Rejetés (somme de contrôle fausse ou format illisible) | 2 | 139 |

### La liste de criblage constituée

| | |
|---|---|
| **Portefeuilles au total** | **1 577** |
| Dont Bitcoin | **568** |
| Cités par les deux sources | 957 |
| Apportés par OpenSanctions seule | 620 |
| Apportés par OFAC seule | **0** |
| Acceptés sans pouvoir être vérifiés | 13 |
| Incohérences source / format signalées | 1 |

### « Pourquoi deux sources, alors qu'OFAC n'en apporte aucune de plus ? »

La question est légitime : OpenSanctions contient **100 %** des adresses
publiées par le Trésor américain. Les 620 adresses supplémentaires viennent
d'ailleurs — 614 du ministère de la Défense israélien (`il_mod_crypto`), 6 du
Trésor français (`fr_tresor_gels_avoir`).

On garde quand même la lecture directe d'OFAC, pour deux raisons.
**La fraîcheur** : OpenSanctions moissonne les sources périodiquement, le Trésor
publie en direct. **La détection de panne** : si le moissonneur d'OpenSanctions
casse, on perdrait 957 adresses sans le savoir. Lire OFAC séparément donne un
nombre à comparer — et un système de criblage de sanctions ne devrait pas
dépendre d'un agrégateur unique pour la chose même qui justifie son existence.

### Le réseau n'est pas fiable, et c'est mesuré

| Observation | Valeur |
|---|---|
| Débit constaté vers OpenSanctions | 5 à 11 Mo/s |
| Coupure sur un téléchargement de 350 Mo | 1 fois sur 4 essais |
| Position de la coupure | 252,7 Mo |
| Reprise par en-tête `Range` acceptée par le serveur | oui (`206 Partial Content`) |
| Durée avec reprise | 752 s au lieu d'un échec |

C'est cette mesure, et non une précaution de principe, qui justifie le
mécanisme de reprise décrit en [DECISIONS.md](DECISIONS.md) § D5.

### Absence de doublon, vérifiée

Seconde exécution du pipeline sur la même journée, immédiatement après la
première :

```
OFAC          957 portefeuilles -> {'matched': 957, 'upserted': 0, 'modified': 957}
OpenSanctions 1577 portefeuilles -> {'matched': 1577, 'upserted': 0, 'modified': 1577}

avant : 1577 portefeuilles
apres : 1577 portefeuilles
-> AUCUN DOUBLON
```

`upserted: 0` sur la seconde passe : aucune ligne n'a été créée en double.
Reproduisez-le avec l'option `--idempotence` du script de démonstration.

### Le criblage lui-même

Les 568 adresses Bitcoin tiennent dans un ensemble Python de quelques dizaines
de kilo-octets. Mesuré : **1 000 000 de tests d'appartenance en 0,056 s**, soit
17,9 millions par seconde. Aucune base de données n'est interrogée par
transaction — c'est ce qui rendra le criblage du flux temps réel possible sans
infrastructure lourde.

### Durée d'une exécution complète

| Étape | Durée |
|---|---|
| Ingestion OFAC | 4,2 s |
| Ingestion OpenSanctions | 58,3 s |
| Pipeline complet, deux passes (démonstration `--idempotence`) | 316,7 s |

### Le DAG, réellement exécuté

Ces cinq tâches ne sont pas une capture d'écran d'intention : c'est l'état d'une
exécution du 30/07/2026, déclenchée par l'ordonnanceur.

```
task_id                state    start_date                  end_date
preparer_base          success  2026-07-30T09:19:08+00:00   2026-07-30T09:19:11+00:00
ingerer_opensanctions  success  2026-07-30T09:19:13+00:00   2026-07-30T09:20:11+00:00
ingerer_ofac           success  2026-07-30T09:52:21+00:00   2026-07-30T09:52:50+00:00
purger_bronze          success  2026-07-30T09:52:51+00:00   2026-07-30T09:52:53+00:00
consigner              success  2026-07-30T09:52:55+00:00   2026-07-30T09:52:57+00:00
```

Et le compte rendu que la tâche `consigner` a laissé dans MongoDB :

```json
{ "total_wallets": 1577,
  "by_chain": { "BTC": 568, "TRX": 491, "USDT": 342, "ETH": 109, "LTC": 17,
                "DOGE": 10, "XMR": 9, "BCH": 7, "DASH": 5, "ZEC": 5, "…": 1 },
  "multi_source": 957, "with_disagreement": 1, "unvalidated": 13 }
```

C'est ce document qu'on consulte quand on se demande pourquoi la liste n'a pas
bougé : il contient, pour chaque source, les octets lus, les rejets, les
coupures réseau et la durée.

---

## 5. Le temps réel, mesuré

### Ce que donne réellement le flux Bitcoin

Relevé sur 838 transactions du flux `blockchain.info`, le 30/07/2026.

| Mesure | Valeur |
|---|---|
| Débit | **2,0 à 3,6 transactions/s** |
| Taille moyenne d'un message | 1 654 octets |
| Taille maximale observée | **169 804 octets** |
| Écart médian entre deux transactions | 511 ms |
| Écart au 95ᵉ centile | 1 029 ms |
| Adresses d'**entrée** décodées | **371 / 371 — 100 %** |
| Adresses de **sortie** décodées | 374 / 729 — 51,3 % |

**Les 48,7 % de sorties sans adresse ne sont pas un défaut.** Vérifié sur 256
cas : ce sont **toutes** des sorties `OP_RETURN`, portant **zéro satoshi**.
Ce sont des porteuses de données, qui ne peuvent recevoir aucun fonds par
construction. La couverture des sorties qui transportent de la valeur est donc
complète.

### Performance de la chaîne complète

Latence mesurée entre l'instant où le producteur reçoit le message et l'instant
où le criblage rend son verdict — deux horodatages pris sur la même machine.

| Mesure | Valeur |
|---|---|
| Débit soutenu en régime établi | 3,4 à 4,6 tx/s |
| Débit en rattrapage de retard | **19 à 54 tx/s** |
| Latence médiane | **57 ms** |
| Latence p95 (60 dernières secondes) | **73 à 75 ms** |
| Messages illisibles | **0** |

> **Deux p95 sont publiés, et ce n'est pas une coquetterie.** Après un incident,
> les messages rattrapés affichent une latence de 80 à 120 s — c'est exact, ils
> ont réellement attendu. Mais ces valeurs restent dans la fenêtre de 5 000
> échantillons pendant seize minutes. `latence_p95_ms` montre qu'un incident a
> eu lieu ; `latence_p95_recente_ms` montre l'état courant. Les confondre ferait
> croire que le système est lent alors qu'il traite en 57 ms.

### Épreuve n°1 — coupure réseau complète du producteur

Le conteneur est débranché du réseau Docker pendant 75 secondes.

```
13:22:05  flux interrompu (Connection to remote host was lost) — reconnexion dans 2 s  [n°1]
13:22:07  flux interrompu (Temporary failure in name resolution) — reconnexion dans 4 s [n°2]
13:22:11  flux interrompu (Temporary failure in name resolution) — reconnexion dans 8 s [n°3]
13:22:19  flux interrompu (Temporary failure in name resolution) — reconnexion dans 16 s [n°4]
          ── réseau rétabli ──
13:22:36  connecte a wss://ws.blockchain.info/inv, abonnement aux transactions non confirmees
13:22:42  678 transactions publiees | 2.43 tx/s | 4 reconnexion(s)
13:23:43  967 transactions publiees | 2.84 tx/s | 4 reconnexion(s)
```

**Reconnexion 13 secondes après le rétablissement.** Le processus n'est jamais
mort : `restart: unless-stopped` n'a pas eu à intervenir, c'est le code qui a
tenu.

### Épreuve n°2 — panne du consommateur, producteur maintenu

Le service `criblage` est arrêté 90 secondes pendant que le producteur continue
d'écrire dans Kafka.

```
GROUP     TOPIC    PARTITION  CURRENT-OFFSET  LOG-END-OFFSET  LAG
criblage  tx.raw   0          7407            7407            0
```

Au redémarrage, le consommateur traite **574 transactions à 19 tx/s** — six fois
le débit du flux — puis retombe à 3,3 tx/s une fois à jour. `LAG 0` : **aucune
transaction perdue.**

C'est cette épreuve, et rien d'autre, qui justifie Kafka dans ce projet. Avec
une file en mémoire, ces 90 secondes de transactions auraient disparu.

### Les alertes : des faits, et des dossiers

**Le défaut corrigé.** Première version : une ligne d'alerte par **adresse**
touchée. Mesure : **49 alertes pour 16 transactions**, dont une transaction en
générant 57 à elle seule. Un analyste qui voit 57 lignes pour un seul virement
cesse de regarder l'outil.

**Le modèle à deux niveaux :**

| | Unité | Clé | Répond à |
|---|---|---|---|
| **Alerte** | une transaction | `txid` | *que s'est-il passé ?* |
| **Dossier** | une entité | nom du détenteur | *sur quoi dois-je travailler ?* |

Vérifié sur le même jeu de données : **49 → 16 alertes → 1 dossier.**

```
gravite    entite            alertes   valeur exposee              statut
--------------------------------------------------------------------------
critique   Xiaobing YAN           16   287.64968477 BTC            nouvelle
```

**Les quatre niveaux de gravité :**

| Niveau | Condition | Réaction attendue |
|---|---|---|
| `CRITIQUE` | une adresse **de la liste officielle** est impliquée | blocage immédiat, obligation légale |
| `HAUTE` | valeur exposée ≥ 1 BTC | traitement dans la journée |
| `MOYENNE` | valeur exposée ≥ 0,01 BTC | traitement dans la semaine |
| `BASSE` | en dessous | revue par lots |

`CRITIQUE` ignore volontairement le montant : 600 satoshis vers une adresse
publiée par une autorité engagent une obligation légale. C'est aussi ce qui
distingue les **8 adresses officielles** des **26 déduites** par co-dépense —
même risque, mais seules les premières déclenchent `CRITIQUE`.

**La notification.** Avant, une alerte était une ligne de journal : *si personne
ne regarde, personne ne sait*. Désormais chaque dossier dépassant le seuil part
sur deux canaux :

```json
{"horodatage": "2026-07-31T01:48:41Z", "dossier": "entite:xiaobing-yan",
 "gravite": "critique", "entite": "Xiaobing YAN", "alertes": 16,
 "valeur_exposee_btc": 287.64968477, "statut": "nouvelle", "adresses": [...]}
```

| Canal | État | Pourquoi |
|---|---|---|
| Fichier `dossiers.jsonl` | **actif** | ne dépend d'aucun service, survit au redémarrage, n'importe quel outil sait suivre un fichier |
| Crochet HTTP | désactivé par défaut | fourni sans être imposé — aucun service externe n'est requis |

Pour le consulter :

```bash
docker compose exec criblage tail -5 /var/alertes/dossiers.jsonl
```

### Une alerte, réellement déclenchée

24 transactions rejouées → **49 alertes en 3,0 secondes**. Extrait :

```
[6] sortie de fonds sanctionnes
    adresse    : 1EpMiZkQVekM5ij12nMiEwttFPcDK9XhX6  (emetteur)
    detenteur  : Xiaobing YAN
    montant    : 128 000 000 sat (1.28000000 BTC)
    transaction: c326d6af290eb42c6e690d6d57b6c60322ae6bd3910e4d4ebd48f336e485d880
    origine    : rejeu   statut : confirmee
    latence de detection : 107 ms
```

Cette transaction `c326d6af…` touche **trois** adresses sanctionnées à la fois —
1,28 + 0,83 + 0,45 BTC. C'est une opération de regroupement où l'entité a balayé
plusieurs de ses portefeuilles. Elle n'a pas été fabriquée : elle est dans la
blockchain, et le criblage l'a trouvée seul.

### Épreuve n°3 — la source d'historique tombe, non simulée

Survenue **pendant la vérification finale**, ce qui en fait la meilleure preuve
possible. `mempool.space` a cessé de répondre — délai dépassé à 30 s — alors que
le flux Bitcoin tournait normalement (5,33 tx/s, aucune reconnexion) et que
`blockchain.info` répondait en 1 s.

```
historique indisponible via mempool.space pour 12QtD5BF… (handshake operation timed out)
rejeu de 12QtD5BF… (Xiaobing YAN) : 47 transactions disponibles via blockchain.info
```

**49 alertes — exactement le même résultat** qu'avec la source primaire. Le
rejeu essaie deux sources et abandonne après trois échecs consécutifs avec un
message nommant la cause, au lieu de parcourir 72 adresses à 45 s de délai
chacune (54 minutes de blocage muet dans la première version).

### Ce que la démonstration prouve, et ce qu'elle ne prouve pas

Elle prouve que la chaîne fonctionne de bout en bout. Elle **ne prétend pas**
que ces transactions viennent de se produire.

Les adresses sanctionnées sont gelées, saisies ou abandonnées — c'est
exactement l'effet recherché par une sanction. Sur les ~400 000 transactions
Bitcoin quotidiennes, la probabilité qu'une des 568 adresses surveillées
apparaisse pendant une soutenance de trente minutes est proche de zéro. Une
plateforme qu'on ne peut pas voir alerter ne démontre rien.

On rejoue donc de vraies transactions confirmées, récupérées via mempool.space.
Chaque alerte issue du rejeu porte `origine: "rejeu"` en base : **elle ne peut
pas être confondue** avec une détection en direct. Le compteur du script
distingue explicitement les deux.

---

## 6. La contamination — comment on suit l'argent

### Le problème en une image

Une adresse sanctionnée envoie 1 bitcoin. Le bénéficiaire le mélange avec
9 bitcoins parfaitement propres, puis reverse le tout. Le troisième acteur
a-t-il reçu de l'argent sanctionné ? **Oui — mais un dixième.**

Toute la difficulté tient dans ce chiffre. Trois doctrines s'opposent :

| Règle | Principe | Résultat ici | Verdict |
|---|---|---|---|
| **Poison** | une entrée sale ⇒ toutes les sorties sales | 100 % | fabrique de la valeur sale |
| **Haircut** | chaque sortie hérite de la **proportion** sale | **10 %** | **retenue** |
| **FIFO** | premier entré, premier sorti (*Clayton's case*) | 0 % ou 100 % | exige un ordre que la blockchain ne donne pas |

Le haircut est retenu pour une raison **vérifiable, et testée** : c'est la seule
règle qui **conserve la valeur sale**. Un bitcoin sale entre, un bitcoin sale
sort. Le poison en fabriquerait dix.

```
part_sortante  =  ( Σ valeur_entrée × part_entrée )  /  ( Σ valeur_entrée )
```

Toutes les sorties héritent de la **même** part, quelle que soit leur taille :
c'est la conséquence directe du modèle biparti — le pot est commun, personne ne
peut dire quelle entrée a financé quelle sortie.

### Pourquoi un graphe biparti

La tentation est de relier l'expéditeur au bénéficiaire : `(Alice) --2 BTC--> (Bob)`.
**C'est faux.** Une transaction Bitcoin prend *n* entrées et produit *m*
sorties, et rien dans le protocole ne dit laquelle a financé laquelle.

```
Alice   1,0 BTC ─┐                 ┌─> Bob     1,4 BTC
                 ├─> [ tx abc ] ───┤
Carole  1,0 BTC ─┘                 └─> Diane   0,6 BTC
```

On garde donc la transaction comme nœud à part entière :
`(:Adresse)-[:ALIMENTE]->(:Transaction)-[:CREDITE]->(:Adresse)`.

### Deux choix qu'il faut assumer

**Le maximum sur les chemins, pas la moyenne.** Une adresse atteinte par deux
chemins, l'un à 40 % et l'autre à 3 %, est retenue à 40 %. Un analyste veut le
**lien le plus fort**, pas une moyenne qui le diluerait.

**Un seuil de coupure**, 0,1 % par défaut. Sans lui, la contamination se
propage à la blockchain entière avec des parts infinitésimales. Une adresse à
0,0001 % n'est pas une piste, c'est du bruit — et la poursuivre coûte des
heures d'appels réseau.

### Le coût, mesuré — et la parade

| Mesure du 30/07/2026 | Valeur |
|---|---|
| Facteur de branchement (bénéficiaires par adresse) | **9,5** |
| Débit soutenable de l'API (latence, pas quota) | 0,26 appel/s |
| Exploration **aveugle** à 3 sauts | ~2 888 adresses — **3,1 heures** |

Une exploration en largeur est donc hors de portée d'une démonstration. Et
inutile : la plupart de ces 2 888 adresses ne reçoivent que quelques milliers
de satoshis contaminés.

**La parade : explorer dans l'ordre où un enquêteur travaille.** À chaque saut,
on propage la contamination sur ce qu'on connaît déjà, puis on ne poursuit que
les adresses portant le plus de **valeur contaminée**. Ce n'est pas une
optimisation greffée après coup, c'est la question métier elle-même. Et ce
qu'on abandonne au plafond est toujours ce qui porte le moins d'argent sale.

### Résultat mesuré

Construction du **30/07/2026 à 22:10 UTC, déclenchée par Airflow seul** — sans
intervention. Paramètres de production : 8 adresses de départ, 3 sauts, plafond
de 60 adresses poursuivies par saut, seuil 0,1 %.

| | |
|---|---|
| Durée totale | **115 s** |
| Appels réseau | **9** |
| Lectures du cache | 107 |
| Transactions collectées | 861 |
| Adresses dans le graphe | 14 100 |
| Arêtes | 21 634 |
| **Adresses contaminées** | **1 391** |

> Neuf appels réseau pour 861 transactions : c'est le cache qui travaille. Sans
> lui, la même construction coûterait ~6 minutes de réseau à chaque exécution.

Répartition par distance à une adresse sanctionnée :

| Distance | Adresses |
|---|---|
| 0 saut — sanctionnées (départ) | 8 |
| 1 saut | 50 |
| 2 sauts | 289 |
| 3 sauts | **1 044** |

Les cinq premiers bénéficiaires indirects, par valeur contaminée reçue :

| # | Adresse | Part | Valeur contaminée | Saut |
|---|---|---|---|---|
| 1 | `1KGf2X44fTz3oXhEn3C9e8YYNsPQQoMsfW` | **100,00 %** | **913,43 BTC** | 3 |
| 2 | `1M4wAEiCSDuQLAyqYSn3JwGev41gN7Q4Et` | 11,07 % | 512,25 BTC | 3 |
| 3 | `1La5BmmoKNntspBodPf6SP8Hjam4vdWaTD` | 35,13 % | 361,17 BTC | 1 |
| 4 | `16P21ZWgj6ijqviPeHHnLW5vhe8q77yfwG` | 100,00 % | 300,00 BTC | 1 |
| 5 | `1MJuULqkfMotsyB3xhgHJGUe6NYcAXmMKQ` | 35,13 % | 277,53 BTC | 2 |

La première ligne mérite un arrêt : **100 % de contamination à trois sauts**.
Cela signifie que ces 913 bitcoins ont traversé trois transactions **sans jamais
être mélangés à des fonds propres**. Ce n'est pas une dilution progressive, c'est
une chaîne de transfert directe — exactement le motif qu'un analyste cherche.

> **Le parcours est borné, pas exhaustif**, et le programme le dit : 1 056
> adresses restent dans la frontière non explorée. Prétendre à l'exhaustivité
> serait faux — un saut de plus en révélerait davantage.

### Suivre l'argent ne suffit pas — la co-dépense

La propagation décrite plus haut suit **l'argent**. Elle manque donc les
adresses qu'une entité sanctionnée **possède** mais vers lesquelles elle n'a
jamais rien envoyé directement.

**Le principe.** Pour dépenser un bitcoin, il faut signer avec la clé privée
qui le contrôle. Si une transaction consomme des fonds venant de deux adresses,
c'est que **les deux clés étaient dans le même portefeuille**. Ce n'est pas une
corrélation statistique, c'est une contrainte cryptographique.

**Ce que ça a corrigé.** Mesure du 31/07/2026 : **26 adresses** co-signaient
avec une adresse OFAC, dont **quatre que le système classait à 0 % de
contamination**.

| Adresse | Avant | Après | Verdict du produit |
|---|---|---|---|
| `1NNX32J8prJSai3PHV3aiWs4mW9GPfNqcF` | 0,00 % | **100 %** | RIEN TROUVÉ → **ALERTE** |
| `1QJpBDssSJcgyLUwbeiwidSb8wqA3Xa4cW` | 0,00 % | **100 %** | RIEN TROUVÉ → **ALERTE** |
| `13rdxcGzgvBjZKTP2j1maALK6nkyK22Dk3` | 0,00 % | **100 %** | RIEN TROUVÉ → **ALERTE** |
| `1EMgX4EjinCJAJvRFBSUFtixrtaCN8fZFN` | 0,00 % | **100 %** | RIEN TROUVÉ → **ALERTE** |

Toutes appartiennent à *Xiaobing YAN*. C'étaient des **faux négatifs** — le
défaut le plus grave possible pour un outil de conformité, et c'est le système
lui-même qui les a révélés.

### Le piège de la co-dépense : le CoinJoin

Il existe **un** cas où cette heuristique donne une réponse fausse. Dans un
**CoinJoin**, des inconnus mettent volontairement leurs fonds en commun pour
brouiller les pistes — chacun signe sa propre entrée, les clés ne sont pas dans
le même portefeuille.

Appliquer le regroupement à un CoinJoin reviendrait à déclarer que des dizaines
d'inconnus forment une seule entité, et à **contaminer des innocents**.

On les détecte à leur signature — au moins 3 entrées et au moins 3 sorties d'un
montant **exactement** identique, ce qui n'arrive jamais par hasard — et on les
exclut. **8 CoinJoin écartés** sur la dernière construction.

> Le seuil est à 3 sorties égales et non 2 : un paiement et son rendu de monnaie
> peuvent tomber juste. Mieux vaut exclure à tort une transaction ordinaire que
> fusionner à tort des inconnus.

### Ce que le système distingue — et ne confond jamais

| | Nombre | Nature |
|---|---|---|
| `Sanctionnee` | **8** | publiée par une autorité — un **fait** |
| `MemeEntite` | **26** | déduite par co-dépense — une **inférence** |
| `FortementContaminee` | 896 | calcul de propagation |
| `Contaminee` | 487 | calcul de propagation |

Le niveau de risque des 26 est le même que celui des 8. **L'affirmation ne l'est
pas.** Le système ne doit jamais faire dire à l'OFAC ce qu'il n'a pas écrit.

### Le rôle exact de Neo4j

Neo4j **ne calcule pas** la contamination : c'est une agrégation pondérée par
la valeur, qui s'écrit mal en Cypher et se teste mal. Elle reste une fonction
Python pure, couverte par 28 tests.

Neo4j apporte trois choses qu'aucune autre brique ne donne :

| Apport | Pourquoi ça compte |
|---|---|
| Requêtes de chemin à longueur variable `-[*1..6]->` | produit la **preuve** : par où l'argent est passé, et non juste un pourcentage |
| Persistance du graphe | l'exploration coûte des minutes, le rejeu est instantané |
| Visualisation sur http://localhost:7474 | montrer une chaîne vaut mieux que la décrire |

---

## 7. L'interface

**http://localhost:8090** — quatre écrans, aucune installation.

| Écran | Pour qui | Ce qu'il montre |
|---|---|---|
| **Vérification** | le commerçant | on colle une adresse, on obtient un verdict et le chemin de l'argent |
| **Dossiers** | l'analyste conformité | la file de travail, les alertes qui tombent en direct |
| **Graphe** | tous | la propagation, en plan radial ou en volume |
| **Métriques** | le jury | débit et latence, mesurés en continu |

### Ce qu'elle pèse

| | |
|---|---|
| Dépendances Python ajoutées | **0** — `http.server` de la bibliothèque standard |
| Paquets npm | **0** — aucune étape de build |
| Image Docker supplémentaire | **0 Mo** — réutilise l'image de flux |
| **Premier chargement** | **49,6 Ko** (HTML + CSS + JS) |
| Three.js, chargé **au clic** sur « Volume 3D » | 675,4 Ko |
| Requête réseau sortante | **0**, imposé par en-tête `Content-Security-Policy` |

Les polices sont celles du système — Segoe UI et Consolas sous Windows. Aucune
n'est téléchargée : **le site fonctionne hors ligne**, ce qui compte le jour
d'une soutenance dans une salle au Wi-Fi capricieux.

### Le parcours de démonstration — 10 minutes

**① Le problème (1 min)** — écran *Vérification*, cliquez sur
« une adresse sanctionnée ».

> Verdict **REFUS** en 15 ms. *« Cette adresse est sur la liste du Trésor
> américain. C'est le cas facile : n'importe quel outil le détecte. »*

**② Le vrai problème (2 min)** — cliquez sur « 913 BTC contaminés à 100 % ».

> Verdict **ALERTE**, 100 %, 3 virements, réponse en 11 ms. La chaîne complète
> s'affiche : *Xiaobing YAN [LISTE OFAC]* → 3 transactions → l'adresse vérifiée.
>
> *« Cette adresse n'est sur aucune liste. Aucune banque ne la refuserait. Et
> pourtant 913 bitcoins qu'elle détient viennent d'une entité gelée, en trois
> virements et sans aucun mélange. »*
>
> Cliquez un lien blockstream : **la preuve est publique et vérifiable.**

**③ Le faux négatif corrigé (1 min)** — cliquez sur « révélée par co-dépense ».

> *« Cette adresse était classée propre par ma première version. Elle a
> co-signé une transaction avec une adresse sanctionnée — donc la même personne
> détient les deux clés. Mon système a révélé sa propre faille. »*

**④ Le temps réel (2 min)** — onglet *Dossiers*.

> 16 alertes regroupées en 1 dossier, gravité critique, 287,65 BTC exposés.
> *« Une alerte par transaction, pas par adresse : sinon un seul virement en
> générait 57. »* Changez le statut d'un dossier : le cycle de vie est tracé.
>
> Laissez tourner : les alertes apparaissent **sans rechargement**.

**⑤ L'ampleur (2 min)** — onglet *Graphe*.

> Plan radial : un anneau par saut, 200 adresses les plus contaminées sur 1 404.
> Survolez un point. Puis basculez en **Volume 3D** : la profondeur porte la
> distance à une adresse sanctionnée.

**⑥ La preuve que ça tourne (2 min)** — onglet *Métriques*.

> Débit, latence médiane et p95, courbes sur 6 heures. *« Tout vient de la base.
> Aucune valeur n'est figée. »*

### Les routes de l'API

| Route | Rend |
|---|---|
| `GET /api/etat` | compteurs du bandeau |
| `GET /api/verifier?adresse=…` | le verdict — `directe=0` limite aux niveaux 1 et 2 |
| `GET /api/chaine?adresse=…` | le chemin de preuve depuis Neo4j |
| `GET /api/dossiers` | la file de travail |
| `GET /api/alertes?limite=…&depuis=…` | alertes récentes |
| `GET /api/metriques` | série sur 6 heures |
| `GET /api/graphe?limite=…` | nœuds et arêtes, borné à 200 |
| `GET /api/dossier/statut?dossier=…&statut=…` | fait avancer un dossier |
| `GET /api/flux` | flux d'événements — les alertes poussées en direct |

Toute saisie est validée à la frontière : longueur, caractères, **et somme de
contrôle**. Une adresse mal saisie est refusée **avant** de déclencher le moindre
appel réseau sortant.

---

## 8. Le piège qu'on a trouvé — et qui vaut le détour

Le fichier que tout le monde utilise pour la liste américaine est `sdn.csv`. Il
n'a pas de colonne pour les adresses crypto : elles sont concaténées dans un
champ de texte libre appelé `Remarks`. **Ce champ est coupé net à 1 000
caractères.**

Conséquence, mesurée sur le fichier réel :

| | `sdn.csv` | `sdn.xml` |
|---|---|---|
| Mentions « Digital Currency Address » | 463 | **963** |
| Portefeuilles exploitables | 445 | **957** |
| Dont Bitcoin | 242 | **522** |
| Adresses tranchées en plein milieu | 11 | 0 |

Les entités tronquées sont exactement celles qui comptent, celles qui cumulent
des dizaines d'adresses : HYDRA MARKET, BLENDER.IO, GARANTEX, CHATEX, SUEX.
Et la coupure ne fait pas perdre une adresse par entité — elle fait perdre
**tout ce qui suit le millième caractère**.

**Comment on s'en est aperçu.** Le code vérifie la somme de contrôle de chaque
adresse avant de l'accepter. Des adresses Bitcoin publiées par le Trésor
américain échouaient à ce contrôle. Plutôt que de les jeter en silence, on a
cherché pourquoi : elles étaient coupées. Le projet lit donc le XML.

---

## 9. Où regarder quand ça casse

| Symptôme | Où regarder | Cause habituelle |
|---|---|---|
| `docker compose up` échoue sur un port | `docker compose ps`, `Get-NetTCPConnection -LocalPort 27018,8081` | Un service local occupe déjà le port. Copiez `.env.example` en `.env` et changez `MONGO_PORT` / `AIRFLOW_PORT`. |
| L'interface Airflow ne répond pas | `docker compose logs airflow-webserver` | Démarrage encore en cours : comptez 60 s après `up`. |
| Le DAG n'apparaît pas | `docker compose exec airflow-scheduler airflow dags list-import-errors` | Erreur de syntaxe dans le DAG, ou `PYTHONPATH` qui ne voit pas `/opt/airflow/src`. |
| Une tâche Airflow échoue en boucle | Interface Airflow → tâche → *Logs* | Source injoignable. Le message dit combien d'octets avaient été lus avant l'abandon. |
| La liste ne se met pas à jour | Collection `ingestion_runs` dans MongoDB | Chaque exécution y laisse son compte rendu : octets lus, rejets, coupures. |
| **Aucune transaction n'arrive** | `docker compose logs producteur` | Cherchez `flux interrompu` : le producteur se reconnecte seul, avec une attente qui double. Si le message se répète sans fin, c'est la connexion Internet. |
| **Aucune alerte ne se déclenche** | `docker compose logs criblage` | Comportement **normal** en direct : les adresses sanctionnées ne bougent quasiment plus (voir § 5). Utilisez `demo_phase2.py` pour en provoquer une. |
| Le criblage ne voit pas la liste | `docker compose logs criblage \| grep "liste surveillee"` | Le DAG Airflow n'a pas encore tourné. Le consommateur recharge de lui-même toutes les 300 s. |
| Le consommateur prend du retard | commande `LAG` ci-dessous | Retard normal après un redémarrage : il rattrape à ~19 tx/s. S'il ne diminue pas, regardez la mémoire de `criblage`. |
| `producteur` ou `criblage` en `unhealthy` | `docker compose logs <service>` | La boucle n'a pas avancé depuis 120 s. C'est un blocage réel, pas un processus mort — Docker aurait déjà redémarré ce dernier. |
| Le disque se remplit | `docker system df` | Purgez le bronze (`BRONZE_RETENTION_DAYS`), la rétention Kafka (`KAFKA_RETENTION_HOURS`), ou le cache de construction (`docker builder prune`). |

### Regarder les données à la main

```bash
docker compose exec mongo mongosh sanctions_radar --eval "db.silver_sanctioned_wallets.countDocuments({chain:'BTC'})"
```
```bash
docker compose exec mongo mongosh sanctions_radar --eval "db.alertes.find().sort({detectee_a:-1}).limit(3).pretty()"
```
```bash
docker compose exec mongo mongosh sanctions_radar --eval "db.metriques_flux.find().sort({mesuree_a:-1}).limit(1).pretty()"
```

### Vérifier le retard du consommateur Kafka

```bash
docker compose exec kafka /opt/kafka/bin/kafka-consumer-groups.sh --bootstrap-server localhost:9092 --group criblage --describe
```

`LAG 0` signifie que le criblage est à jour. Un `LAG` qui grandit sans jamais
redescendre est le seul vrai signal d'alarme de la chaîne temps réel.

### Tout arrêter, tout effacer

```bash
docker compose down            # arrête, garde les données
docker compose down -v         # arrête et supprime les données
```

---

## 10. Organisation du dépôt

```
docker-compose.yml           les 8 services
docker/airflow/              image Airflow (l'officielle + 4 dépendances)
docker/streaming/            image des services de flux — 240 Mo, Python nu
airflow/dags/
  refresh_sanctions.py       le DAG quotidien des listes
  construire_graphe.py       le DAG hebdomadaire du graphe

src/sanctions_radar/
  chains.py                  reconnaissance d'adresses — fonctions pures, testées
  model.py                   le vocabulaire commun aux deux sources
  http_stream.py             lecture HTTP : reprise sur coupure, confiance TLS
  store.py                   MongoDB : bronze, silver, journal
  pipeline.py                l'enchaînement, partagé par le DAG et la démo
  sources/ofac.py            parseur du XML du Trésor américain
  sources/opensanctions.py   parseur du flux FollowTheMoney

  streaming/                 ── phase 2 ──
    screening.py             LE criblage — fonctions pures, testées
    bitcoin_ws.py            flux WebSocket, reconnexion, délai d'inactivité
    producer.py              WebSocket → Kafka, enveloppe horodatée
    consumer.py              Kafka → criblage → alertes, offsets manuels
    alerts.py                alertes, dossiers, cycle de vie
    gravite.py               les 4 niveaux — pur, testé
    notifications.py         file sur disque + crochet HTTP optionnel
    metrics.py               débit et centiles de latence
    replay.py                rejeu d'historique réel (mempool.space)
    esplora.py               traduction de format — pure, testable partout
    historique.py            quatre sources d'historique, échec rapide
    heartbeat.py             santé : la boucle avance-t-elle vraiment ?

  graphe/                    ── phase 3 ──
    modele.py                graphe biparti Adresse/Transaction — pur
    taint.py                 LA propagation « haircut » — pure, 28 tests
    cluster.py               co-dépense + garde-fou CoinJoin — pur, 19 tests
    explorateur.py           parcours borné guidé par la valeur contaminée
    neo4j_store.py           chargement et requêtes de chemin
    verification.py          LE produit : un verdict sur une adresse
    pipeline.py              l'enchaînement, partagé par le DAG et la démo

  web/                       ── phase 4 ──
    routes.py                les 8 routes — fonctions pures, testées sans serveur
    serveur.py               colle HTTP, bibliothèque standard, zéro dépendance

web/                         l'interface — aucun npm, aucun build
  index.html · app.css · app.js · graphe3d.js
  vendor/three.module.min.js chargé au clic sur « Volume 3D »

tests/                       152 tests, sur des données réellement sanctionnées
  test_chains.py    (40)     reconnaissance et sommes de contrôle
  test_ofac.py      (16)     parseur XML, dont la troncature du CSV
  test_opensanctions.py (14) parseur FollowTheMoney
  test_http_stream.py (12)   coupures réseau simulées
  test_screening.py (25)     le criblage, dont son coût en temps constant
  test_metrics.py   (13)     centiles, fenêtres, non-régressions
  test_replay.py    (11)     traduction Esplora et chaîne complète
  test_heartbeat.py (11)     détection d'une boucle bloquée
  test_historique.py (10)    bascule de source et échec rapide
  test_taint.py     (28)     la propagation, dont la conservation de valeur
  test_explorateur.py (14)   le parcours suit l'argent, pas l'alphabet
  test_cluster.py   (19)     co-dépense, transitivité, exclusion des CoinJoin
  test_alertes.py   (22)     regroupement, gravité, notifications
  test_api.py       (30)     validation aux frontières, bornes, routes

scripts/
  demo_phase1.py             les listes et l'absence de doublon
  demo_phase2.py             le temps réel et les alertes
  demo_phase3.py             le graphe et la chaîne de contamination
  mesure_sources.py          les chiffres de la section 4
DECISIONS.md                 les arbitrages, avec ce qui a été écarté
```

---

## 11. Ce que le temps réel ne peut pas faire seul

Une limite structurelle, dite tout de suite pour que la phase 3 ne parte pas
dans le mur.

Le flux des transactions non confirmées ne donne que ce qui passe **pendant
qu'on écoute**. Il n'apporte aucun historique. Un graphe constitué de quelques
heures d'écoute est un nuage de transactions sans lien entre elles : **il n'y a
rien à propager.** La phase 2 le montre concrètement — le criblage direct
fonctionne parfaitement et ne trouve rien, ce qui est le résultat attendu.

**La parade**, vérifiée : l'historique complet d'une adresse est public et
gratuit.

```
GET https://mempool.space/api/address/{adresse}/txs   →  200, 0,63 s, 47 transactions
GET https://blockchain.info/rawaddr/{adresse}         →  200, 0,51 s
```

C'est déjà ce qu'utilise le rejeu de la phase 2. La phase 3 s'en servira pour
amorcer le graphe avec l'historique réel des adresses sanctionnées, puis
propagera la contamination dessus. Le flux direct garde tout son rôle : il
alimente le débit, les métriques et la reprise sur coupure — et il finira par
toucher le graphe, parce qu'à ce moment-là l'ensemble contaminé ne comptera
plus 568 adresses mais plusieurs milliers.

---

## 12. Suite

| Phase | Contenu | État |
|---|---|---|
| 1 | Socle Docker, ingestion des listes, rafraîchissement quotidien | **livrée** |
| 2 | Flux Bitcoin temps réel, Kafka, criblage direct, alertes | **livrée** |
| 3 | Graphe Neo4j amorcé par l'historique, contamination pondérée sur *n* sauts | **livrée** |
| 4 | Interface web : vérification, dossiers, graphe, métriques | **livrée** |

### État de la *Definition of Done*

| Critère | État |
|---|---|
| `docker compose up -d` monte tout, sans étape manuelle | ✅ vérifié à froid |
| Le flux Bitcoin tourne en continu et survit à une coupure réseau | ✅ épreuve n°1, § 5 |
| Une transaction sanctionnée déclenche une alerte visible | ✅ 49 alertes en 3,0 s, y compris source primaire tombée |
| Airflow rafraîchit les listes tous les jours, sans doublon | ✅ `upserted: 0` |
| Les métriques sont mesurées : débit, latence p95, alertes | ✅ § 5 |
| **La contamination remonte une chaîne sur *n* sauts, paramétrable** | ✅ **§ 6 — 458 adresses, 3 sauts, chaîne affichée** |
| `README.md` et `DECISIONS.md` écrits et à jour | ✅ 30 arbitrages |
| Un inconnu peut rejouer la démonstration | ✅ trois scripts, § 2 |

### Ce qui reste ouvert, dit franchement

| Limite | Pourquoi elle existe |
|---|---|
| Le parcours est **borné**, pas exhaustif | 376 adresses écartées au plafond, 285 en frontière. Un saut de plus révélerait davantage — c'est un choix de coût, pas un oubli. |
| La contamination n'a **pas d'attribution d'entité** | On sait qu'une adresse est contaminée à 11 %, pas à qui elle appartient. Le regroupement d'adresses (*clustering*) est un autre métier. |
| Le seuil de 0,1 % est un **choix**, pas une vérité | Aucune autorité ne publie de seuil réglementaire. Il est paramétrable et sa valeur est affichée dans chaque exécution. |
| Les alertes du mempool ne sont **pas reconfirmées** | Une transaction non confirmée peut ne jamais être minée. Le statut est porté, la reconfirmation reste à faire. |
