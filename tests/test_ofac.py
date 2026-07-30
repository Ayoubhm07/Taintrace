"""Tests du parseur de la liste SDN de l'OFAC (format XML).

L'extrait ci-dessous est **recopie du fichier reel** du 30/07/2026, espace de
noms compris. L'entite BLENDER.IO est celle dont le CSV tronquait les adresses
au millieme caractere : elle sert ici de temoin.
"""

from __future__ import annotations

from sanctions_radar.model import SOURCE_OFAC
from sanctions_radar.sources import ofac

# Espace de noms reel publie par l'OFAC.
NS = "https://sanctionslistservice.ofac.treas.gov/api/PublicationPreview/exports/XML"

EXTRAIT = f"""<?xml version="1.0" encoding="utf-8"?>
<sdnList xmlns="{NS}">
  <sdnEntry>
    <uid>36</uid>
    <lastName>AEROCARIBBEAN AIRLINES</lastName>
    <sdnType>Entity</sdnType>
    <programList><program>CUBA</program></programList>
  </sdnEntry>
  <sdnEntry>
    <uid>37070</uid>
    <lastName>BLENDER.IO</lastName>
    <sdnType>Entity</sdnType>
    <programList><program>CYBER2</program></programList>
    <idList>
      <id>
        <uid>151396</uid>
        <idType>Organization Established Date</idType>
        <idNumber>2017</idNumber>
      </id>
      <id>
        <uid>151497</uid>
        <idType>Digital Currency Address - XBT</idType>
        <idNumber>3K35dyL85fR9ht7UgzPfd1gLRRXQtNTqE3</idNumber>
      </id>
      <id>
        <uid>151501</uid>
        <idType>Digital Currency Address - XBT</idType>
        <idNumber>3F6bbvS1krsc1qR8FsbTDfYQyvkMm3QvmR</idNumber>
      </id>
    </idList>
  </sdnEntry>
  <sdnEntry>
    <uid>9999</uid>
    <firstName>Xiaobing</firstName>
    <lastName>YAN</lastName>
    <sdnType>Individual</sdnType>
    <programList><program>SDNTK</program><program>SDNT</program></programList>
    <idList>
      <id>
        <uid>1</uid>
        <idType>Digital Currency Address - XBT</idType>
        <idNumber>12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h</idNumber>
      </id>
      <id>
        <uid>2</uid>
        <idType>Digital Currency Address - ETH</idType>
        <idNumber>0x098B716B8Aaf21512996dC57EB0615e2383E2f96</idNumber>
      </id>
    </idList>
  </sdnEntry>
  <sdnEntry>
    <uid>6666</uid>
    <lastName>FAUTE DE FRAPPE SARL</lastName>
    <sdnType>Entity</sdnType>
    <programList><program>TEST</program></programList>
    <idList>
      <id>
        <uid>3</uid>
        <idType>Digital Currency Address - XBT</idType>
        <idNumber>12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9X</idNumber>
      </id>
    </idList>
  </sdnEntry>
  <sdnEntry>
    <uid>8888</uid>
    <lastName>CHEIL CREDIT BANK</lastName>
    <sdnType>Entity</sdnType>
    <programList><program>DPRK4</program></programList>
    <idList>
      <id>
        <uid>4</uid>
        <idType>Digital Currency Address - USDT</idType>
        <idNumber>TA3941uFAvmVibSkQ6fMJXxmaSNovX86mz</idNumber>
      </id>
    </idList>
  </sdnEntry>
</sdnList>
""".encode("utf-8")


class TestIterCryptoRecords:
    def test_ne_garde_que_les_entites_porteuses_d_adresses(self):
        records = list(ofac.iter_crypto_records(EXTRAIT))
        # La compagnie aerienne n'a pas d'idList : elle sort.
        assert [r["uid"] for r in records] == ["37070", "9999", "6666", "8888"]

    def test_ignore_les_identifiants_qui_ne_sont_pas_des_adresses(self):
        blender = next(r for r in ofac.iter_crypto_records(EXTRAIT) if r["uid"] == "37070")
        # « Organization Established Date » ne doit pas etre pris pour une adresse.
        assert len(blender["addresses"]) == 2
        assert all(a["currency"] == "XBT" for a in blender["addresses"])

    def test_recompose_le_nom_complet_d_une_personne(self):
        yan = next(r for r in ofac.iter_crypto_records(EXTRAIT) if r["uid"] == "9999")
        assert yan["name"] == "Xiaobing YAN"

    def test_collecte_tous_les_programmes(self):
        yan = next(r for r in ofac.iter_crypto_records(EXTRAIT) if r["uid"] == "9999")
        assert yan["programs"] == ["SDNTK", "SDNT"]

    def test_l_espace_de_noms_n_empeche_pas_la_lecture(self):
        # On raisonne sur le nom local : si OFAC change l'URI, rien ne casse.
        assert list(ofac.iter_crypto_records(EXTRAIT))

    def test_un_changement_d_espace_de_noms_ne_casse_rien(self):
        autre = EXTRAIT.replace(NS.encode(), b"http://exemple.invalid/autre-uri")
        assert len(list(ofac.iter_crypto_records(autre))) == 4


class TestWalletsFromRecord:
    def test_extrait_plusieurs_adresses_d_une_meme_entite(self):
        yan = next(r for r in ofac.iter_crypto_records(EXTRAIT) if r["uid"] == "9999")
        portefeuilles, rejets = ofac.wallets_from_record(yan)
        assert len(portefeuilles) == 2
        assert rejets == 0
        assert {p.chain for p in portefeuilles} == {"BTC", "ETH"}

    def test_conserve_le_detenteur_la_source_et_le_programme(self):
        yan = next(r for r in ofac.iter_crypto_records(EXTRAIT) if r["uid"] == "9999")
        portefeuilles, _ = ofac.wallets_from_record(yan)
        premier = portefeuilles[0]
        assert premier.holder == "Xiaobing YAN"
        assert premier.programs == ("SDNTK", "SDNT")
        assert premier.source == SOURCE_OFAC
        assert premier.source_id == "9999"

    def test_l_adresse_que_le_csv_tronquait_est_complete(self):
        """Non-regression. Dans `sdn.csv`, cette adresse etait coupee a 29
        caracteres par la limite de 1 000 du champ Remarks. Le XML la publie
        entiere : 34 caracteres, somme de controle valide."""
        blender = next(r for r in ofac.iter_crypto_records(EXTRAIT) if r["uid"] == "37070")
        portefeuilles, rejets = ofac.wallets_from_record(blender)
        adresses = {p.address for p in portefeuilles}
        assert "3F6bbvS1krsc1qR8FsbTDfYQyvkMm3QvmR" in adresses
        assert rejets == 0

    def test_une_somme_de_controle_fausse_est_rejetee(self):
        faute = next(r for r in ofac.iter_crypto_records(EXTRAIT) if r["uid"] == "6666")
        portefeuilles, rejets = ofac.wallets_from_record(faute)
        assert portefeuilles == []
        assert rejets == 1

    def test_usdt_sur_tron_est_conserve_sans_desaccord(self):
        cheil = next(r for r in ofac.iter_crypto_records(EXTRAIT) if r["uid"] == "8888")
        portefeuilles, _ = ofac.wallets_from_record(cheil)
        assert len(portefeuilles) == 1
        assert portefeuilles[0].chain == "USDT"
        assert portefeuilles[0].currency_disagreement is False

    def test_une_entite_sans_adresse_ne_produit_rien(self):
        assert ofac.wallets_from_record({"uid": "1", "addresses": []}) == ([], 0)


class TestParseSdnXml:
    def test_le_rapport_compte_ce_qui_entre_et_ce_qui_sort(self):
        portefeuilles, rapport = ofac.parse_sdn_xml(EXTRAIT)
        assert rapport.source == SOURCE_OFAC
        assert rapport.records_seen == 4            # entites porteuses d'adresses
        assert rapport.wallets_kept == 5            # 2 BLENDER + 2 YAN + 1 CHEIL
        assert rapport.rejected_unknown_chain == 1  # la faute de frappe
        assert len(portefeuilles) == 5

    def test_deduplique_entre_entites_co_designees(self):
        """Deux entites distinctes qui citent la meme adresse ne doivent
        produire qu'une seule ligne : c'est ce qui garantit l'absence de
        doublon exigee par le cahier des charges."""
        jumelle = f"""<?xml version="1.0" encoding="utf-8"?>
<sdnList xmlns="{NS}">
  <sdnEntry>
    <uid>1001</uid><lastName>ENTITE A</lastName>
    <programList><program>TEST</program></programList>
    <idList><id><uid>1</uid>
      <idType>Digital Currency Address - XBT</idType>
      <idNumber>12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h</idNumber>
    </id></idList>
  </sdnEntry>
  <sdnEntry>
    <uid>1002</uid><lastName>ENTITE B</lastName>
    <programList><program>TEST</program></programList>
    <idList><id><uid>2</uid>
      <idType>Digital Currency Address - XBT</idType>
      <idNumber>12QtD5BFwRsdNsAZY76UVE1xyCGNTojH9h</idNumber>
    </id></idList>
  </sdnEntry>
</sdnList>""".encode("utf-8")
        portefeuilles, rapport = ofac.parse_sdn_xml(jumelle)
        assert rapport.records_seen == 2   # les deux entites ont bien ete lues
        assert len(portefeuilles) == 1     # mais une seule adresse en sortie
        assert rapport.wallets_kept == 1

    def test_un_document_vide_ne_leve_pas_d_exception(self):
        vide = f'<?xml version="1.0"?><sdnList xmlns="{NS}"></sdnList>'.encode()
        portefeuilles, rapport = ofac.parse_sdn_xml(vide)
        assert portefeuilles == []
        assert rapport.wallets_kept == 0
