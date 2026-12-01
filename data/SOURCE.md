# Source des données

| | |
|---|---|
| **Nom** | Open-Meteo — API « Weather Forecast » (`/v1/forecast`) |
| **URL** | https://open-meteo.com/ — endpoint : https://api.open-meteo.com/v1/forecast |
| **Date de récupération** | 01/12/2026 |
| **Licence** | Données sous CC BY 4.0 (attribution : « Weather data by Open-Meteo.com ») ; API gratuite pour un usage **non commercial** uniquement |
| **Limites de l'API** | < 10 000 appels par jour (usage gratuit) ; pas de clé d'API nécessaire |
| **Lieu** | Perm, Russie — latitude 58.0105, longitude 56.2502 (grille du modèle : 58.0276 N, 56.1826 E, altitude 150 m) |
| **Fuseau** | Asia/Yekaterinburg (UTC+5), heure locale sans fuseau dans le CSV |
| **Données personnelles** | Aucune : données météorologiques agrégées sur une maille de grille |

## Récupération et reproductibilité

1. `notebooks/ingestion_source.ipynb` interroge l'API (`past_days=31`, `forecast_days=16`, pas horaire),
   nettoie les données et écrit `data/meteo_perm.csv`.
2. Le fichier est lu par le
   serveur MCP (DuckDB) et par `viz.py`.

Le CSV est versionné dans le dépôt : l'application ne télécharge rien au lancement.

## Couverture

- **Période** : du 2026-10-31 00:00 au 2026-12-16 23:00 (heure locale), soit **47 jours**.
- **Volume** : 1 128 lignes (une par heure), 15 colonnes.
- **Passé / futur** : les 31 jours précédant la récupération sont des **analyses** ; les
  16 jours à partir du 2026-12-01 (384 heures) sont des **prévisions**. La colonne `is_forecast`
  les distingue.

## Colonnes

| Colonne | Type | Unité | Description |
|---|---|---|---|
| `date` | timestamp | — | Heure locale (UTC+5), début de l'heure |
| `temperature_2m` | float | °C | Température de l'air à 2 m |
| `relative_humidity_2m` | float | % | Humidité relative à 2 m |
| `precipitation` | float | mm | Précipitations cumulées sur l'heure précédente (pluie, averses, neige en équivalent eau) |
| `precipitation_probability` | float | % | Probabilité de précipitation |
| `snowfall` | float | cm | Chute de neige cumulée sur l'heure précédente |
| `snow_depth_cm` | float | cm | Épaisseur du manteau neigeux (Open-Meteo livre des mètres ; converti en cm par `prepare_csv.py`) |
| `visibility` | float | m | Visibilité horizontale |
| `soil_temperature_0cm` | float | °C | Température du sol en surface |
| `soil_temperature_6cm` | float | °C | Température du sol à 6 cm |
| `soil_temperature_18cm` | float | °C | Température du sol à 18 cm |
| `soil_temperature_54cm` | float | °C | Température du sol à 54 cm |
| `is_day` | int (0/1) | — | 1 = jour, 0 = nuit (booléen dans le pickle) |
| `sunshine_duration` | float | s | Secondes d'ensoleillement dans l'heure (0–3600) |
| `is_forecast` | int (0/1) | — | 1 = prévision (à partir du 2026-11-24), ajouté par `prepare_csv.py` |

## Nettoyage appliqué

| Étape | Justification |
|---|---|
| Imputation des NaN par la moyenne des 10 voisins (5 avant, 5 après) | Série continue issue de capteurs/modèle ; seules les 4 colonnes `soil_temperature_*` étaient incomplètes (18 valeurs manquantes chacune, en fin de série) |
| Heure locale sans fuseau, `snow_depth` en cm, ajout de `is_forecast` | Faciliter les requêtes SQL et la lecture (`prepare_csv.py`) |
| Doublons | Aucun (un pas horaire régulier) |

## Limites et biais connus

- **Pas de mesures de station** : les valeurs « passées » sont des analyses de modèle numérique, à la
  résolution de la maille (~11 km) ; elles peuvent s'écarter des relevés de la station de Perm.
- **Données imputées en fin de série** : les 18 dernières heures (à partir du 2026-12-09 06:00) des
  températures du sol sont une **imputation**, pas une prévision du modèle. Comme les 10 voisins
  utilisés ne sont plus que du passé immédiat, la valeur se stabilise (quasi constante) ; à ne pas
  interpréter.
- **Fiabilité des prévisions** : elle décroît avec l'horizon ; le 15ᵉ jour est très incertain.
  `precipitation_probability` n'a de sens qu'en prévision : sur le passé elle reflète l'analyse.
- **Fenêtre courte** (47 jours, fin d'automne) : pas de saisonnalité, pas de comparaison
  interannuelle ; une moyenne ne représente pas le climat de Perm.
- **Visibilité** et **ensoleillement** sont des variables modélisées, moins fiables que la température.
