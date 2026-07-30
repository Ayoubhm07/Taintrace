# Image Airflow du projet.
#
# Une seule dependance s'ajoute a l'image officielle : le pilote MongoDB.
# On construit une image plutot que d'utiliser _PIP_ADDITIONAL_REQUIREMENTS,
# qui reinstallerait les paquets a chaque demarrage de chaque conteneur.
FROM apache/airflow:2.10.5-python3.11

COPY docker/airflow/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt
