"""Persistance du graphe dans Neo4j et requetes de preuve.

CE QUE NEO4J APPORTE, ET CE QU'IL N'APPORTE PAS
-------------------------------------------------
Il **n'apporte pas** le calcul de contamination : c'est une agregation
ponderee par la valeur, qui s'ecrit mal en Cypher et se teste mal. Elle reste
en Python pur, dans `taint.py`.

Il apporte trois choses qu'aucune autre brique du projet ne donne :

1. **Les requetes de chemin a longueur variable.** `-[*1..6]->` retrouve en une
   ligne la chaine de transactions entre une entite sanctionnee et un
   beneficiaire. C'est la **preuve** qu'un analyste doit produire : non pas
   « cette adresse est contaminee a 25 % », mais « voici par ou est passe
   l'argent ».
2. **La persistance du graphe.** L'exploration coute des minutes de reseau ;
   le graphe, lui, se rejoue instantanement.
3. **La visualisation**, sur http://localhost:7474. Montrer une chaine de
   contamination vaut mieux que la decrire.

LE MODELE
---------
    (:Adresse {adresse, sanctionnee, detenteur, part, saut})
      -[:ALIMENTE {valeur}]->
    (:Transaction {txid, horodatage, total_entree, total_sortie})
      -[:CREDITE {valeur}]->
    (:Adresse)

Biparti, parce qu'une transaction Bitcoin melange n entrees et m sorties sans
qu'on puisse dire laquelle a finance laquelle. Voir `modele.py`.
"""

from __future__ import annotations

import logging

from neo4j import GraphDatabase

from .. import config
from .modele import Graphe
from .taint import Propagation

log = logging.getLogger(__name__)

# Ecriture par lots. Un `UNWIND` de 1 000 elements est le compromis habituel
# entre le cout d'un aller-retour et la taille d'une transaction Neo4j.
TAILLE_LOT = 1000


def pilote(uri: str | None = None, utilisateur: str | None = None,
           mot_de_passe: str | None = None):
    return GraphDatabase.driver(
        uri or config.NEO4J_URI,
        auth=(utilisateur or config.NEO4J_USER,
              mot_de_passe or config.NEO4J_PASSWORD),
        # Sans ce reglage, chaque `CREATE CONSTRAINT ... IF NOT EXISTS` sur une
        # contrainte deja presente emet une notification de niveau INFORMATION
        # de dix lignes. Les rendre visibles reviendrait a noyer les vrais
        # avertissements sous du bruit previsible et sans consequence.
        notifications_min_severity="WARNING",
    )


def preparer(session) -> None:
    """Cree les contraintes. Idempotent.

    Les contraintes d'unicite ne sont pas cosmetiques : elles rendent les
    `MERGE` deterministes et creent l'index qui evite un balayage complet a
    chaque insertion.
    """
    session.run("CREATE CONSTRAINT adresse_unique IF NOT EXISTS "
                "FOR (a:Adresse) REQUIRE a.adresse IS UNIQUE")
    session.run("CREATE CONSTRAINT transaction_unique IF NOT EXISTS "
                "FOR (t:Transaction) REQUIRE t.txid IS UNIQUE")


def vider(session) -> None:
    """Efface le graphe. Utilise avant une reconstruction complete."""
    session.run("MATCH (n) DETACH DELETE n")


def _lots(elements, taille=TAILLE_LOT):
    elements = list(elements)
    for debut in range(0, len(elements), taille):
        yield elements[debut:debut + taille]


def charger(session, graphe: Graphe, propagation: Propagation,
            detenteurs: dict[str, str] | None = None,
            revelees: dict[str, str] | None = None) -> dict:
    """Ecrit le graphe et les resultats de contamination dans Neo4j.

    `revelees` distingue les adresses ajoutees par l'heuristique de co-depense
    de celles reellement publiees par une autorite. Confondre les deux
    reviendrait a faire dire a l'OFAC ce qu'il n'a jamais ecrit.
    """
    detenteurs = detenteurs or {}
    revelees = revelees or {}
    preparer(session)

    # --- Transactions ------------------------------------------------------
    transactions = [{
        "txid": t.txid,
        "horodatage": t.horodatage,
        "total_entree": t.total_entree,
        "total_sortie": t.total_sortie,
        "frais": t.frais,
    } for t in graphe.transactions.values()]

    for lot in _lots(transactions):
        session.run(
            "UNWIND $lot AS l MERGE (t:Transaction {txid: l.txid}) "
            "SET t.horodatage = l.horodatage, t.total_entree = l.total_entree, "
            "    t.total_sortie = l.total_sortie, t.frais = l.frais",
            lot=lot)

    # --- Adresses, avec leur contamination ---------------------------------
    adresses = []
    for adresse in graphe.adresses:
        contamination = propagation.contaminations.get(adresse)
        revelee_par = revelees.get(adresse)
        adresses.append({
            "adresse": adresse,
            # Sanctionnee au sens strict : publiee par une autorite. Une
            # adresse revelee par co-depense est au meme niveau de risque, mais
            # ce n'est pas la meme affirmation.
            "sanctionnee": bool(contamination and contamination.saut == 0
                                and revelee_par is None),
            "meme_entite_que": revelee_par,
            "detenteur": detenteurs.get(adresse),
            "part": round(contamination.part, 8) if contamination else 0.0,
            "part_pourcent": contamination.part_pourcent if contamination else 0.0,
            "valeur_contaminee": contamination.valeur_contaminee if contamination else 0,
            "saut": contamination.saut if contamination else None,
        })

    for lot in _lots(adresses):
        session.run(
            "UNWIND $lot AS l MERGE (a:Adresse {adresse: l.adresse}) "
            "SET a.sanctionnee = l.sanctionnee, a.detenteur = l.detenteur, "
            "    a.part = l.part, a.part_pourcent = l.part_pourcent, "
            "    a.valeur_contaminee = l.valeur_contaminee, a.saut = l.saut, "
            # Ne pas oublier ce champ ici : le dictionnaire Python peut le
            # contenir sans qu'il soit ecrit, la clause SET est la seule qui
            # decide. Defaut rencontre le 31/07/2026 — l'etiquette MemeEntite
            # restait a zero alors que le calcul avait bien trouve 26 adresses.
            "    a.meme_entite_que = l.meme_entite_que",
            lot=lot)

    # --- Aretes ------------------------------------------------------------
    alimente = [{"adresse": m.adresse, "txid": t.txid, "valeur": m.valeur}
                for t in graphe.transactions.values() for m in t.entrees]
    credite = [{"adresse": m.adresse, "txid": t.txid, "valeur": m.valeur}
               for t in graphe.transactions.values() for m in t.sorties]

    for lot in _lots(alimente):
        session.run(
            "UNWIND $lot AS l MATCH (a:Adresse {adresse: l.adresse}) "
            "MATCH (t:Transaction {txid: l.txid}) "
            "MERGE (a)-[r:ALIMENTE]->(t) SET r.valeur = l.valeur", lot=lot)
    for lot in _lots(credite):
        session.run(
            "UNWIND $lot AS l MATCH (t:Transaction {txid: l.txid}) "
            "MATCH (a:Adresse {adresse: l.adresse}) "
            "MERGE (t)-[r:CREDITE]->(a) SET r.valeur = l.valeur", lot=lot)

    etiquettes = poser_etiquettes(session)
    return {"transactions": len(transactions), "adresses": len(adresses),
            "aretes": len(alimente) + len(credite), "etiquettes": etiquettes}


# Seuils d'etiquetage. Ils ne servent qu'a l'affichage : la part exacte reste
# lisible sur chaque noeud. Un analyste travaille sur des ordres de grandeur
# avant de regarder les decimales.
SEUIL_FORTE = 0.50      # au-dela : la moitie des fonds recus est contaminee
SEUIL_FAIBLE = 0.001    # en deca : bruit, on considere l'adresse propre


def poser_etiquettes(session) -> dict:
    """Ajoute des etiquettes de gravite pour que le graphe soit LISIBLE.

    POURQUOI CETTE ETAPE EXISTE
    ---------------------------
    Neo4j colore les noeuds par **etiquette**, jamais par valeur de propriete.
    Sans cette etape, une adresse contaminee a 100 % et une adresse
    parfaitement propre s'affichent de la meme couleur : l'information est
    dans la base mais invisible a l'ecran. Un graphe qu'on ne peut pas lire
    d'un coup d'oeil ne sert a rien pour une enquete.

    On pose donc quatre niveaux de gravite, qui deviennent quatre couleurs :

        :Sanctionnee          l'adresse figure sur une liste officielle
        :FortementContaminee  plus de la moitie des fonds recus est sale
        :Contaminee           entre le seuil de bruit et la moitie
        :Propre               rien de detectable

    Les memes etiquettes sont posees sur les transactions, calculees a partir
    de la part des adresses qu'elles creditent.
    """
    # On efface d'abord : une adresse peut changer de categorie d'une
    # construction a l'autre, et une etiquette perimee est un contresens.
    for etiquette in ("Sanctionnee", "MemeEntite", "FortementContaminee",
                      "Contaminee", "Propre"):
        session.run(f"MATCH (n:{etiquette}) REMOVE n:{etiquette}")

    session.run("MATCH (a:Adresse) WHERE a.sanctionnee = true SET a:Sanctionnee")
    # Adresses dont une entite sanctionnee detient la cle privee, etabli par
    # co-depense. Meme niveau de risque, mais ce n'est pas la meme affirmation :
    # aucune autorite ne les a publiees.
    session.run("MATCH (a:Adresse) WHERE a.meme_entite_que IS NOT NULL "
                "SET a:MemeEntite")
    session.run(
        "MATCH (a:Adresse) WHERE a.sanctionnee = false AND a.part >= $s "
        "SET a:FortementContaminee", s=SEUIL_FORTE)
    session.run(
        "MATCH (a:Adresse) WHERE a.sanctionnee = false "
        "AND a.part >= $bas AND a.part < $haut SET a:Contaminee",
        bas=SEUIL_FAIBLE, haut=SEUIL_FORTE)
    session.run(
        "MATCH (a:Adresse) WHERE coalesce(a.part, 0.0) < $bas SET a:Propre",
        bas=SEUIL_FAIBLE)

    # Une transaction herite de la part la plus forte parmi les adresses
    # qu'elle credite : c'est ce qu'elle a effectivement transmis.
    session.run("""
        MATCH (t:Transaction)-[:CREDITE]->(a:Adresse)
        WITH t, max(coalesce(a.part, 0.0)) AS part
        SET t.part = part, t.part_pourcent = round(part * 10000) / 100.0
    """)
    session.run(
        "MATCH (t:Transaction) WHERE t.part >= $s SET t:FortementContaminee",
        s=SEUIL_FORTE)
    session.run(
        "MATCH (t:Transaction) WHERE t.part >= $bas AND t.part < $haut "
        "SET t:Contaminee", bas=SEUIL_FAIBLE, haut=SEUIL_FORTE)
    session.run(
        "MATCH (t:Transaction) WHERE coalesce(t.part, 0.0) < $bas SET t:Propre",
        bas=SEUIL_FAIBLE)

    compte = session.run("""
        MATCH (n)
        RETURN sum(CASE WHEN n:Sanctionnee THEN 1 ELSE 0 END) AS sanctionnees,
               sum(CASE WHEN n:MemeEntite THEN 1 ELSE 0 END) AS meme_entite,
               sum(CASE WHEN n:FortementContaminee THEN 1 ELSE 0 END) AS fortes,
               sum(CASE WHEN n:Contaminee THEN 1 ELSE 0 END) AS moyennes,
               sum(CASE WHEN n:Propre THEN 1 ELSE 0 END) AS propres
    """).single()
    return dict(compte) if compte else {}


def chaine_vers(session, adresse: str, sauts_max: int = 6) -> list[dict]:
    """Retrouve le chemin de transactions entre une entite sanctionnee et une adresse.

    C'est LA requete qui justifie Neo4j. Un chemin de longueur variable, ecrit
    en une ligne, qui produit la piece a conviction :

        (LAZARUS) -> tx1 -> (intermediaire) -> tx2 -> (beneficiaire)

    `sauts_max` est double car le graphe est biparti : traverser une
    transaction coute deux aretes.
    """
    resultat = session.run(
        f"""
        MATCH chemin = (source:Adresse {{sanctionnee: true}})
                       -[:ALIMENTE|CREDITE*1..{sauts_max * 2}]->
                       (cible:Adresse {{adresse: $adresse}})
        RETURN [n IN nodes(chemin) |
                  CASE WHEN n:Adresse THEN {{type: 'adresse', valeur: n.adresse,
                                             detenteur: n.detenteur,
                                             part: n.part_pourcent}}
                       ELSE {{type: 'transaction', valeur: n.txid}} END] AS etapes,
               length(chemin) AS longueur
        ORDER BY longueur ASC
        LIMIT 5
        """,
        adresse=adresse)
    return [{"etapes": ligne["etapes"], "sauts": ligne["longueur"] // 2}
            for ligne in resultat]


def plus_contaminees(session, limite: int = 10) -> list[dict]:
    """Classement des beneficiaires indirects, par valeur contaminee recue."""
    resultat = session.run(
        """
        MATCH (a:Adresse)
        WHERE a.sanctionnee = false AND a.valeur_contaminee > 0
        RETURN a.adresse AS adresse, a.part_pourcent AS part,
               a.valeur_contaminee AS valeur, a.saut AS saut
        ORDER BY a.valeur_contaminee DESC
        LIMIT $limite
        """, limite=limite)
    return [dict(ligne) for ligne in resultat]


def resume(session) -> dict:
    ligne = session.run(
        """
        MATCH (t:Transaction) WITH count(t) AS transactions
        MATCH (a:Adresse) WITH transactions, count(a) AS adresses,
             sum(CASE WHEN a.sanctionnee THEN 1 ELSE 0 END) AS sanctionnees,
             sum(CASE WHEN a.valeur_contaminee > 0 AND NOT a.sanctionnee
                      THEN 1 ELSE 0 END) AS contaminees
        RETURN transactions, adresses, sanctionnees, contaminees
        """).single()
    return dict(ligne) if ligne else {}
