"""Interface Streamlit : chat avec l'agent météo de Perm + affichage des graphiques Plotly.

Lancement : python -m streamlit run app.py
"""
import asyncio
import os
import re
import uuid

import streamlit as st
import streamlit.components.v1 as components

from agent import OLLAMA_BASE_URL, OLLAMA_MODEL, AgentError, check_ollama, run_agent

HERE = os.path.dirname(os.path.abspath(__file__))
CHART_RE = re.compile(r"assets/[\w\-]+\.html")

EXAMPLES = [
    "Quelle est la température moyenne sur toute la période ?",
    "Quels sont les 5 jours les plus froids ?",
    "Combien de jours avec plus de 1 mm de précipitations ?",
    "Montre-moi un tableau de bord de la météo.",
    "Dessine-moi un graphique représentant l'évolution de la température au fil des jours.",
    "Montre-moi la relation entre la visibilité et les chutes de neige.",
    "Quels sont les records de température et de précipitations ?",
]

st.set_page_config(page_title="Météo de Perm", page_icon="🌨️", layout="wide")
st.title("Assistant météo — Perm")
def _period() -> str:
    try:
        import pandas as pd
        d = pd.read_csv(os.path.join(HERE, "data", "meteo_perm.csv"), usecols=["date"], parse_dates=["date"])["date"]
        return f"{d.min():%d/%m/%Y} → {d.max():%d/%m/%Y}"
    except Exception:  # noqa: BLE001
        return "période inconnue"


st.caption(f"Données Open-Meteo ({_period()}, prévisions incluses). Pose une question en français.")

if "thread_id" not in st.session_state:
    st.session_state.thread_id = str(uuid.uuid4())
    st.session_state.history = []  # [{role, content, steps, charts}]


def show_chart(rel_path: str, key: str):
    full = os.path.join(HERE, rel_path)
    if os.path.exists(full):
        with open(full, encoding="utf-8") as f:
            components.html(f.read(), height=780 if "dashboard" in rel_path else 480, scrolling=True)
    else:
        st.warning(f"Graphique introuvable : {rel_path}")


def show_message(msg: dict, idx: int):
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])
        for j, path in enumerate(msg.get("charts", [])):
            show_chart(path, f"{idx}-{j}")
        if msg.get("steps"):
            with st.expander(f"🔧 {len(msg['steps'])} appel(s) de tool"):
                for s in msg["steps"]:
                    retry = f" — 🔁 réparation {s['tentative']}" if s.get("tentative") else ""
                    st.markdown(f"**{s['tool']}** `{s['args']}`{retry}")
                    st.code(s["resultat"], language="text")


with st.sidebar:
    st.header("Statut")
    ollama_ok = check_ollama()
    if ollama_ok:
        st.success(f"Ollama OK — modèle `{OLLAMA_MODEL}`")
    else:
        st.error(f"Ollama injoignable ({OLLAMA_BASE_URL}). Lance `ollama serve` puis `ollama pull {OLLAMA_MODEL}`.")
    st.header("Exemples")
    clicked = None
    for q in EXAMPLES:
        if st.button(q, use_container_width=True):
            clicked = q
    if st.button("🗑️ Nouvelle conversation", use_container_width=True):
        st.session_state.thread_id = str(uuid.uuid4())
        st.session_state.history = []
        st.rerun()

for i, m in enumerate(st.session_state.history):
    show_message(m, i)

question = st.chat_input("Ex. : quel jour a-t-il fait le plus froid ?") or clicked
if question:
    st.session_state.history.append({"role": "user", "content": question})
    show_message(st.session_state.history[-1], len(st.session_state.history) - 1)
    with st.chat_message("assistant"):
        with st.spinner("L'agent réfléchit…"):
            try:
                answer, steps = asyncio.run(run_agent(question, st.session_state.thread_id))
                charts = list(dict.fromkeys(
                    p for s in steps if s["tool"] in ("make_dashboard", "plot_series", "plot_relation")
                    for p in CHART_RE.findall(s["resultat"])
                ))
                reply = {"role": "assistant", "content": answer, "steps": steps, "charts": charts}
            except AgentError as e:
                reply = {"role": "assistant", "content": f"⚠️ {e}"}
            except Exception as e:  # noqa: BLE001
                reply = {"role": "assistant", "content": f"⚠️ Erreur inattendue : {e}"}
    st.session_state.history.append(reply)
    st.rerun()
