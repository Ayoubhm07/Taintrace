# Image des deux services de flux (producteur et consommateur).
#
# POURQUOI PAS L'IMAGE AIRFLOW DEJA CONSTRUITE
# ---------------------------------------------
# Elle pese 2,17 Go et embarque un ordonnanceur, un serveur web et plus de
# deux cents dependances. Le producteur et le consommateur sont deux boucles
# de moins de deux cents lignes. Une image Python minimale suffit, demarre en
# une seconde au lieu de vingt, et consomme une fraction de la memoire — ce qui
# compte sur une machine ou tournent deja Kafka, MongoDB, PostgreSQL et Airflow.
FROM python:3.11-slim

# Les dependances d'abord : cette couche ne change presque jamais et reste en
# cache quand seul le code metier evolue.
COPY docker/streaming/requirements.txt /tmp/requirements.txt
RUN pip install --no-cache-dir -r /tmp/requirements.txt && rm /tmp/requirements.txt

# Le code est monte en volume par docker-compose, pas copie : on le modifie
# sans reconstruire l'image.
ENV PYTHONPATH=/app/src \
    PYTHONUNBUFFERED=1

WORKDIR /app

# Utilisateur non privilegie : ces services parlent au reseau public, rien ne
# justifie qu'ils tournent en root.
RUN useradd --create-home --uid 1000 radar

# Le repertoire de la file d'alertes doit exister AVANT le montage du volume et
# appartenir a `radar`. Docker recopie la propriete du repertoire de l'image sur
# le volume nomme ; sans cette ligne, le volume appartient a root et le service
# echoue avec « Permission denied » — panne rencontree le 31/07/2026.
RUN mkdir -p /var/alertes && chown radar:radar /var/alertes

USER radar
