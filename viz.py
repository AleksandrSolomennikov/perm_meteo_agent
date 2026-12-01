"""Tools locaux LangChain (@tool) qui produisent des graphiques Plotly.

Contrairement aux tools du serveur MCP (process séparé, protocole MCP), ces tools
s'exécutent dans le process de l'agent. Chacun enregistre un fichier HTML dans
assets/ et retourne une `str` : chemin du fichier + résumé chiffré.

Tools : make_dashboard, plot_series, plot_relation.
"""
import os

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from langchain_core.tools import tool
from plotly.subplots import make_subplots

HERE = os.path.dirname(os.path.abspath(__file__))
CSV_PATH = os.path.join(HERE, "data", "meteo_perm.csv")
ASSETS = os.path.join(HERE, "assets")

COLUMNS = {
    "temperature_2m": "Température 2 m (°C)",
    "relative_humidity_2m": "Humidité relative (%)",
    "precipitation": "Précipitations (mm/h)",
    "precipitation_probability": "Probabilité de précipitation (%)",
    "snowfall": "Chute de neige (cm/h)",
    "snow_depth_cm": "Épaisseur de neige (cm)",
    "visibility": "Visibilité (m)",
    "soil_temperature_0cm": "Sol 0 cm (°C)",
    "soil_temperature_6cm": "Sol 6 cm (°C)",
    "soil_temperature_18cm": "Sol 18 cm (°C)",
    "soil_temperature_54cm": "Sol 54 cm (°C)",
    "sunshine_duration": "Ensoleillement (s/h)",
}
SOIL = ["soil_temperature_0cm", "soil_temperature_6cm", "soil_temperature_18cm", "soil_temperature_54cm"]
# Palette lisible (daltonisme) : bleu, orange, vert, violet
C_MAIN, C_ALT, C_GREEN, C_PURPLE = "#2a6fdb", "#e8710a", "#1b9e77", "#7b3fb5"
FORECAST_FILL = "rgba(150,150,150,0.15)"


def _load() -> pd.DataFrame:
    """Toutes les données du CSV. Pas de filtre par date : les dates proposées par le LLM
    étaient souvent inventées (ex. 2024) et donnaient des graphiques vides."""
    df = pd.read_csv(CSV_PATH, parse_dates=["date"])
    if df.empty:
        raise ValueError("le fichier CSV est vide")
    return df


def _forecast_span(df: pd.DataFrame):
    fc = df.loc[df["is_forecast"] == 1, "date"]
    return (fc.min(), fc.max()) if len(fc) else None


def _save(fig: go.Figure, name: str) -> str:
    os.makedirs(ASSETS, exist_ok=True)
    fig.write_html(os.path.join(ASSETS, name), include_plotlyjs=True, full_html=True)
    return f"assets/{name}"  # chemin relatif à la racine du projet


@tool
def make_dashboard() -> str:
    """Génère un tableau de bord Plotly de 4 graphiques (température horaire, précipitations
    journalières, température du sol à 4 profondeurs, épaisseur de neige) et l'enregistre
    dans assets/dashboard.html. Utilise toujours toutes les données ; aucun argument."""
    try:
        df = _load()
        df["jour"] = df["date"].dt.floor("D")
        daily = df.groupby("jour").agg(
            precip=("precipitation", "sum"),
            snow=("snowfall", "sum"),
            depth=("snow_depth_cm", "mean"),
            **{c: (c, "mean") for c in SOIL},
        )
        fig = make_subplots(
            rows=2, cols=2,
            subplot_titles=(
                "Température de l'air (°C, horaire)",
                "Précipitations et neige par jour",
                "Température moyenne du sol par jour (°C)",
                "Épaisseur du manteau neigeux (cm)",
            ),
            vertical_spacing=0.16, horizontal_spacing=0.09,
        )
        fig.add_trace(go.Scatter(x=df["date"], y=df["temperature_2m"], name="Température 2 m",
                                 line=dict(color=C_MAIN, width=1.5)), row=1, col=1)
        fig.add_hline(y=0, line=dict(color="grey", dash="dot", width=1), row=1, col=1)
        fig.add_trace(go.Bar(x=daily.index, y=daily["precip"], name="Précipitations (mm)",
                             marker_color=C_MAIN), row=1, col=2)
        fig.add_trace(go.Bar(x=daily.index, y=daily["snow"], name="Neige tombée (cm)",
                             marker_color=C_ALT), row=1, col=2)
        for col, color in zip(SOIL, [C_ALT, C_GREEN, C_PURPLE, C_MAIN]):
            fig.add_trace(go.Scatter(x=daily.index, y=daily[col], name=COLUMNS[col],
                                     line=dict(color=color)), row=2, col=1)
        fig.add_trace(go.Scatter(x=daily.index, y=daily["depth"], name="Neige au sol (cm)",
                                 fill="tozeroy", line=dict(color=C_PURPLE)), row=2, col=2)
        span = _forecast_span(df)
        if span:  # zone grisée = prévisions
            for r, c in [(1, 1), (1, 2), (2, 1), (2, 2)]:
                fig.add_vrect(x0=span[0], x1=span[1], fillcolor=FORECAST_FILL, line_width=0,
                              row=r, col=c)
        fig.update_layout(
            title="Météo de Perm — tableau de bord (zone grisée = prévisions)",
            template="plotly_white", height=760, barmode="group",
            legend=dict(orientation="h", y=-0.1),
        )
        path = _save(fig, "dashboard.html")
        return (
            f"Graphique enregistré : {path}\n"
            f"Période : {df['date'].min():%Y-%m-%d} → {df['date'].max():%Y-%m-%d}. "
            f"Température min/moy/max : {df['temperature_2m'].min():.1f} / "
            f"{df['temperature_2m'].mean():.1f} / {df['temperature_2m'].max():.1f} °C. "
            f"Précipitations totales : {df['precipitation'].sum():.1f} mm. "
            f"Épaisseur de neige max : {df['snow_depth_cm'].max():.1f} cm."
        )
    except Exception as e:  # noqa: BLE001
        return f"Erreur dans make_dashboard : {e}"


@tool
def plot_series(column: str) -> str:
    """Trace l'évolution d'UNE colonne dans le temps (courbe horaire + moyenne journalière)
    et l'enregistre dans assets/series_<colonne>.html. Colonnes : temperature_2m,
    relative_humidity_2m, precipitation, precipitation_probability, snowfall, snow_depth_cm,
    visibility, soil_temperature_0cm/6cm/18cm/54cm, sunshine_duration.
    Utilise toujours toutes les données ; ne pas fournir de dates."""
    try:
        if column not in COLUMNS:
            return f"Erreur : colonne '{column}' inconnue. Colonnes valides : {', '.join(COLUMNS)}."
        df = _load()
        daily = df.set_index("date")[column].resample("D").mean()
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=df["date"], y=df[column], name="Horaire",
                                 line=dict(color=C_MAIN, width=1), opacity=0.55))
        fig.add_trace(go.Scatter(x=daily.index + pd.Timedelta(hours=12), y=daily.values,
                                 name="Moyenne journalière", line=dict(color=C_ALT, width=2.5)))
        span = _forecast_span(df)
        if span:
            fig.add_vrect(x0=span[0], x1=span[1], fillcolor=FORECAST_FILL, line_width=0,
                          annotation_text="prévisions", annotation_position="top left")
        fig.update_layout(title=f"{COLUMNS[column]} — Perm", template="plotly_white",
                          height=450, yaxis_title=COLUMNS[column], legend=dict(orientation="h", y=-0.2))
        path = _save(fig, f"series_{column}.html")
        s = df[column]
        return (
            f"Graphique enregistré : {path}\n"
            f"{COLUMNS[column]} du {df['date'].min():%Y-%m-%d} au {df['date'].max():%Y-%m-%d} : "
            f"min {s.min():.2f}, moyenne {s.mean():.2f}, max {s.max():.2f}."
        )
    except Exception as e:  # noqa: BLE001
        return f"Erreur dans plot_series : {e}"


@tool
def plot_relation(column_x: str, column_y: str) -> str:
    """Trace un nuage de points entre deux colonnes (avec droite de régression) et retourne
    le coefficient de corrélation. Exemple : relative_humidity_2m contre visibility.
    Enregistré dans assets/relation_<x>_<y>.html. Utilise toujours toutes les données ; ne pas fournir de dates."""
    try:
        for c in (column_x, column_y):
            if c not in COLUMNS:
                return f"Erreur : colonne '{c}' inconnue. Colonnes valides : {', '.join(COLUMNS)}."
        df = _load()
        x, y = df[column_x].to_numpy(float), df[column_y].to_numpy(float)
        if np.std(x) == 0 or np.std(y) == 0:
            return "Erreur : une des colonnes est constante sur cette période, corrélation indéfinie."
        r = float(np.corrcoef(x, y)[0, 1])
        slope, intercept = np.polyfit(x, y, 1)
        xs = np.array([x.min(), x.max()])
        fig = go.Figure()
        fig.add_trace(go.Scatter(x=x, y=y, mode="markers", name="Heures",
                                 marker=dict(color=C_MAIN, size=5, opacity=0.4)))
        fig.add_trace(go.Scatter(x=xs, y=slope * xs + intercept, mode="lines",
                                 name=f"Régression (r = {r:.2f})", line=dict(color=C_ALT, width=2.5)))
        fig.update_layout(title=f"{COLUMNS[column_y]} en fonction de {COLUMNS[column_x]}",
                          template="plotly_white", height=450,
                          xaxis_title=COLUMNS[column_x], yaxis_title=COLUMNS[column_y],
                          legend=dict(orientation="h", y=-0.2))
        path = _save(fig, f"relation_{column_x}_{column_y}.html")
        force = "forte" if abs(r) >= 0.7 else "modérée" if abs(r) >= 0.4 else "faible"
        return (
            f"Graphique enregistré : {path}\n"
            f"Corrélation de Pearson entre {column_x} et {column_y} : r = {r:.3f} "
            f"({force}, {len(df)} heures). Corrélation n'est pas causalité."
        )
    except Exception as e:  # noqa: BLE001
        return f"Erreur dans plot_relation : {e}"


LOCAL_TOOLS = [make_dashboard, plot_series, plot_relation]
