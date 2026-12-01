"""Serveur MCP (FastMCP) exposant les données météo horaires de Perm via DuckDB.

Règles respectées :
- chaque tool retourne une `str` (jamais un DataFrame) ;
- les valeurs venant du LLM sont passées en paramètres liés (`?`) ;
- les noms de colonnes / agrégats (qui ne peuvent pas être liés) sont validés
  contre une liste blanche avant d'être insérés dans le SQL ;
- une erreur retourne un message lisible, sans faire planter le serveur.

Lancement manuel : python mcp_meteo_server.py   (transport stdio)
"""
import datetime as dt
import os

import duckdb
from mcp.server.fastmcp import FastMCP

HERE = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(HERE, "data", "meteo_perm.csv")

mcp = FastMCP("meteo-perm")

# Liste blanche : colonne -> (unité, description)
COLUMNS = {
    "temperature_2m": ("°C", "température de l'air à 2 m"),
    "relative_humidity_2m": ("%", "humidité relative à 2 m"),
    "precipitation": ("mm", "précipitations (pluie + neige fondue) sur l'heure"),
    "precipitation_probability": ("%", "probabilité de précipitation"),
    "snowfall": ("cm", "chute de neige sur l'heure"),
    "snow_depth_cm": ("cm", "épaisseur du manteau neigeux"),
    "visibility": ("m", "visibilité"),
    "soil_temperature_0cm": ("°C", "température du sol en surface"),
    "soil_temperature_6cm": ("°C", "température du sol à 6 cm"),
    "soil_temperature_18cm": ("°C", "température du sol à 18 cm"),
    "soil_temperature_54cm": ("°C", "température du sol à 54 cm"),
    "sunshine_duration": ("s", "secondes d'ensoleillement dans l'heure (0-3600)"),
}
AGGREGATES = {"mean": "AVG", "min": "MIN", "max": "MAX", "sum": "SUM"}
MAX_ROWS = 60

_con = duckdb.connect(":memory:")
_con.execute(
    "CREATE TABLE meteo AS SELECT * FROM read_csv(?, header = true)", [CSV_PATH]
)


def _query(sql: str, params: list | None = None) -> list[tuple]:
    # un curseur par appel : pas d'état partagé entre les requêtes
    return _con.cursor().execute(sql, params or []).fetchall()


def _check_column(column: str) -> str | None:
    if column not in COLUMNS:
        return (
            f"Erreur : colonne '{column}' inconnue. "
            f"Colonnes valides : {', '.join(COLUMNS)}."
        )
    return None


def _check_agg(aggregation: str) -> str | None:
    if aggregation not in AGGREGATES:
        return (
            f"Erreur : agrégation '{aggregation}' inconnue. "
            f"Valeurs valides : {', '.join(AGGREGATES)}."
        )
    return None


def _bounds(start_date: str, end_date: str) -> tuple[dt.date, dt.date]:
    """Dates ISO (AAAA-MM-JJ) ; vide = borne du jeu de données."""
    lo, hi = _query('SELECT CAST(MIN("date") AS DATE), CAST(MAX("date") AS DATE) FROM meteo')[0]
    start = dt.date.fromisoformat(start_date) if start_date else lo
    end = dt.date.fromisoformat(end_date) if end_date else hi
    if start > end:
        raise ValueError(f"start_date ({start}) est après end_date ({end}).")
    return start, end


@mcp.tool()
def describe_dataset() -> str:
    """Décrit le jeu de données météo de Perm : période couverte, nombre de lignes,
    date de début des prévisions, colonnes disponibles avec leur unité.
    À appeler en premier pour connaître les colonnes et les dates valides."""
    try:
        n, lo, hi = _query('SELECT COUNT(*), MIN("date"), MAX("date") FROM meteo')[0]
        fc = _query('SELECT MIN("date") FROM meteo WHERE is_forecast = 1')[0][0]
        lines = [
            "Météo horaire de Perm (Russie, 58.01N 56.25E), heure locale UTC+5.",
            f"{n} lignes (1 par heure), du {lo} au {hi}.",
            f"Les heures avant le {fc} sont des analyses du modèle, "
            "les heures à partir du "
            f"{fc} sont des PRÉVISIONS.",
            "Colonnes (nom : unité - description) :",
        ]
        lines += [f"- {c} : {u} - {d}" for c, (u, d) in COLUMNS.items()]
        lines.append(f"Agrégations possibles : {', '.join(AGGREGATES)}.")
        return "\n".join(lines)
    except Exception as e:  # noqa: BLE001
        return f"Erreur lors de la description du jeu de données : {e}"


@mcp.tool()
def get_stat(column: str, aggregation: str = "mean", start_date: str = "", end_date: str = "") -> str:
    """Calcule UNE statistique d'une colonne sur une période.

    Args:
        column: nom de colonne (ex. temperature_2m, precipitation, snow_depth_cm).
        aggregation: mean, min, max ou sum.
        start_date: début inclus, format AAAA-MM-JJ (vide = début du jeu).
        end_date: fin incluse, format AAAA-MM-JJ (vide = fin du jeu).
    """
    try:
        if err := _check_column(column) or _check_agg(aggregation):
            return err
        start, end = _bounds(start_date, end_date)
        # column et aggregation viennent de la liste blanche ; les dates sont liées
        sql = (
            f"SELECT {AGGREGATES[aggregation]}({column}), COUNT(*), "
            "SUM(is_forecast) FROM meteo "
            'WHERE CAST("date" AS DATE) BETWEEN ? AND ?'
        )
        value, n, n_fc = _query(sql, [start, end])[0]
        if not n:
            return f"Aucune donnée entre {start} et {end}."
        unit = COLUMNS[column][0]
        return (
            f"{aggregation} de {column} du {start} au {end} = {value:.2f} {unit} "
            f"({n} heures, dont {int(n_fc)} de prévision)."
        )
    except Exception as e:  # noqa: BLE001
        return f"Erreur dans get_stat : {e}"


@mcp.tool()
def get_daily_values(column: str, aggregation: str = "mean", start_date: str = "", end_date: str = "") -> str:
    """Retourne une valeur par jour (agrégée) pour une colonne, sous forme de tableau texte.
    Utile pour voir une évolution jour par jour. Maximum 60 jours.

    Args:
        column: nom de colonne (ex. temperature_2m).
        aggregation: mean, min, max ou sum (appliqué à chaque jour).
        start_date: début inclus, AAAA-MM-JJ (vide = début du jeu).
        end_date: fin incluse, AAAA-MM-JJ (vide = fin du jeu).
    """
    try:
        if err := _check_column(column) or _check_agg(aggregation):
            return err
        start, end = _bounds(start_date, end_date)
        sql = (
            f'SELECT CAST("date" AS DATE) AS jour, {AGGREGATES[aggregation]}({column}), '
            "MAX(is_forecast) FROM meteo "
            'WHERE CAST("date" AS DATE) BETWEEN ? AND ? GROUP BY jour ORDER BY jour LIMIT ?'
        )
        rows = _query(sql, [start, end, MAX_ROWS])
        if not rows:
            return f"Aucune donnée entre {start} et {end}."
        unit = COLUMNS[column][0]
        out = [f"{aggregation} journalier de {column} ({unit}) :"]
        out += [f"{d} : {v:.2f}{' (prévision)' if f else ''}" for d, v, f in rows]
        return "\n".join(out)
    except Exception as e:  # noqa: BLE001
        return f"Erreur dans get_daily_values : {e}"


@mcp.tool()
def find_extremes(column: str, n: int = 5, highest: bool = True, start_date: str = "", end_date: str = "") -> str:
    """Trouve les N heures où une colonne est la plus haute (ou la plus basse), avec leur date.
    Exemple : les 5 heures les plus froides.

    Args:
        column: nom de colonne.
        n: nombre de résultats (1 à 20).
        highest: True pour les valeurs les plus hautes, False pour les plus basses.
        start_date: début inclus, AAAA-MM-JJ (vide = début du jeu).
        end_date: fin incluse, AAAA-MM-JJ (vide = fin du jeu).
    """
    try:
        if err := _check_column(column):
            return err
        n = max(1, min(int(n), 20))
        start, end = _bounds(start_date, end_date)
        order = "DESC" if highest else "ASC"  # valeur fixe, pas une entrée utilisateur
        sql = (
            f'SELECT "date", {column}, is_forecast FROM meteo '
            'WHERE CAST("date" AS DATE) BETWEEN ? AND ? '
            f'ORDER BY {column} {order}, "date" LIMIT ?'
        )
        rows = _query(sql, [start, end, n])
        if not rows:
            return f"Aucune donnée entre {start} et {end}."
        unit = COLUMNS[column][0]
        label = "plus hautes" if highest else "plus basses"
        out = [f"{len(rows)} valeurs {label} de {column} ({unit}) du {start} au {end} :"]
        out += [f"{d} : {v:.2f}{' (prévision)' if f else ''}" for d, v, f in rows]
        return "\n".join(out)
    except Exception as e:  # noqa: BLE001
        return f"Erreur dans find_extremes : {e}"


@mcp.tool()
def count_days(column: str, aggregation: str, threshold: float, above: bool = True,
               start_date: str = "", end_date: str = "") -> str:
    """Compte les jours où la valeur journalière agrégée d'une colonne dépasse (ou est
    sous) un seuil. Exemple : nombre de jours où la température minimale est < -10 °C.

    Args:
        column: nom de colonne.
        aggregation: mean, min, max ou sum (calculé par jour avant comparaison).
        threshold: seuil numérique, dans l'unité de la colonne.
        above: True pour "strictement supérieur au seuil", False pour "strictement inférieur".
        start_date: début inclus, AAAA-MM-JJ (vide = début du jeu).
        end_date: fin incluse, AAAA-MM-JJ (vide = fin du jeu).
    """
    try:
        if err := _check_column(column) or _check_agg(aggregation):
            return err
        start, end = _bounds(start_date, end_date)
        op = ">" if above else "<"  # valeur fixe, pas une entrée utilisateur
        sql = (
            "SELECT COUNT(*), (SELECT COUNT(DISTINCT CAST(\"date\" AS DATE)) FROM meteo "
            'WHERE CAST("date" AS DATE) BETWEEN ? AND ?) FROM ('
            f'SELECT CAST("date" AS DATE) AS jour FROM meteo '
            'WHERE CAST("date" AS DATE) BETWEEN ? AND ? GROUP BY jour '
            f"HAVING {AGGREGATES[aggregation]}({column}) {op} ?)"
        )
        k, total = _query(sql, [start, end, start, end, float(threshold)])[0]
        unit = COLUMNS[column][0]
        sens = "supérieur" if above else "inférieur"
        return (
            f"{k} jour(s) sur {total} (du {start} au {end}) avec "
            f"{aggregation} journalier de {column} {sens} à {threshold} {unit}."
        )
    except Exception as e:  # noqa: BLE001
        return f"Erreur dans count_days : {e}"


if __name__ == "__main__":
    mcp.run(transport="stdio")
