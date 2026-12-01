"""Agent ReAct (LangGraph) : tools MCP (serveur météo) + tools locaux Plotly (viz.py).

`run_agent(question, thread_id)` est utilisée par le notebook et par app.py.
"""
import os
import re
import sys
import urllib.request

import httpx

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_mcp_adapters.client import MultiServerMCPClient
from langchain_openai import ChatOpenAI
from langgraph.checkpoint.memory import MemorySaver
from langgraph.prebuilt import create_react_agent

from viz import LOCAL_TOOLS

HERE = os.path.dirname(os.path.abspath(__file__))
SERVER_PATH = os.path.join(HERE, "mcp_meteo_server.py")

OLLAMA_BASE_URL = os.environ.get("OLLAMA_BASE_URL", "http://localhost:11434/v1")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2")

SYSTEM_PROMPT = """Tu es un assistant d'analyse de la météo de Perm (Russie). Tu réponds en français.
Tu n'as accès qu'à un jeu de données horaires (température, humidité, précipitations, neige,
visibilité, température du sol, ensoleillement) sur une période récente, prévisions incluses
(les dates exactes viennent de describe_dataset).

RÈGLES OBLIGATOIRES :
1. Si tu ne connais pas encore les colonnes ou les dates disponibles, appelle D'ABORD describe_dataset.
2. Pour tout chiffre, appelle ensuite un tool de données : get_stat (une statistique),
   get_daily_values (évolution jour par jour), find_extremes (records), count_days (comptage de jours).
3. Pour un graphique, appelle EN DERNIER un tool de visualisation : make_dashboard (vue d'ensemble),
   plot_series (une colonne dans le temps), plot_relation (deux colonnes entre elles).
   Appelle d'abord les tools de données si l'utilisateur veut aussi des chiffres.
   Les tools de visualisation prennent TOUJOURS toutes les données : ne leur passe jamais de dates.
4. N'INVENTE JAMAIS un chiffre, une date ou une colonne. Chaque nombre de ta réponse doit venir
   d'un résultat de tool. Si un tool renvoie une erreur, corrige les arguments et réessaie une fois,
   sinon explique le problème.
5. Distingue les prévisions des analyses passées : les tools signalent "(prévision)".
6. Si la question sort du jeu de données (autre ville, autre sujet, climat historique, avenir
   au-delà des prévisions), dis-le clairement et n'appelle aucun tool.
7. Pour une question de suivi ("et pour la veille ?", "montre-le sur un graphique"), réutilise le
   contexte de la conversation (colonne, période) au lieu de redemander.
8. Dates au format AAAA-MM-JJ. Réponse courte : chiffres clés, puis une phrase d'interprétation.
Si un graphique a été créé, mentionne son fichier."""

MAX_REPAIRS = 3  # nombre maximal de tentatives de réparation après la 1re réponse

# Mémoire partagée entre les appels : le thread_id sépare les conversations.
_memory = MemorySaver()


class AgentError(Exception):
    """Erreur d'infrastructure (Ollama ou serveur MCP) avec un message lisible."""


def check_ollama(timeout: float = 2.0) -> bool:
    """True si le serveur Ollama répond."""
    root = OLLAMA_BASE_URL.removesuffix("/v1").rstrip("/")
    try:
        with urllib.request.urlopen(f"{root}/api/tags", timeout=timeout):
            return True
    except Exception:  # noqa: BLE001
        return False


def build_llm(http_async_client: httpx.AsyncClient | None = None):
    # Ollama expose une API compatible OpenAI ; la clé est fictive (aucun secret).
    # Le client HTTP async est passé explicitement : selon la version de langchain-openai,
    # le client par défaut est partagé et lié au 1er event loop. Avec Streamlit
    # (un asyncio.run par question) la 2e question échouait alors avec "Event loop is closed".
    return ChatOpenAI(model=OLLAMA_MODEL, base_url=OLLAMA_BASE_URL, api_key="ollama",
                      temperature=0, http_async_client=http_async_client)


async def build_agent(llm=None):
    # sys.executable : même interpréteur / même venv que le client
    client = MultiServerMCPClient({
        "meteo": {"command": sys.executable, "args": [SERVER_PATH], "transport": "stdio"},
    })
    try:
        mcp_tools = await client.get_tools()
    except Exception as e:  # noqa: BLE001
        raise AgentError(f"Serveur MCP indisponible ({SERVER_PATH}) : {e}") from e
    return create_react_agent(
        llm or build_llm(), mcp_tools + LOCAL_TOOLS, prompt=SYSTEM_PROMPT, checkpointer=_memory
    )


def _text(content) -> str:
    if isinstance(content, str):
        return content
    return "".join(p.get("text", "") if isinstance(p, dict) else str(p) for p in content)


_NUM_RE = re.compile(r"-?\d+(?:[.,]\d+)?")
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}(?:[ T]\d{2}:\d{2}(?::\d{2})?)?|\d{1,2}/\d{1,2}(?:/\d{2,4})?|\d{1,2}\.\d{1,2}\.\d{2,4}")


def _numbers(text: str) -> list[float]:
    text = _DATE_RE.sub(" ", text)
    return [float(n.replace(",", ".")) for n in _NUM_RE.findall(text)]


def _validate(question: str, answer: str, steps: list[dict]) -> list[str]:
    """Contrôles automatiques d'une réponse. Retourne la liste des problèmes (vide = OK)."""
    problems = []
    if not answer.strip():
        problems.append("la réponse est vide")
    # 1. dernier appel de chaque tool en erreur => erreur non corrigée
    last_by_tool = {s["tool"]: s for s in steps}
    for s in last_by_tool.values():
        if s["resultat"].startswith("Erreur"):
            problems.append(f"le tool {s['tool']} a échoué : {s['resultat'][:200]}")
    # 2. anti-hallucination : chaque nombre cité doit venir d'un tool ou de la question
    allowed = _numbers(question) + [n for s in steps for n in _numbers(s["resultat"])]
    invented = []
    for n in _numbers(answer):
        if abs(n) <= 10 and n == int(n):  # petits entiers (rangs, "3 jours"...) tolérés
            continue
        if not any(abs(n - a) <= max(0.051, 0.01 * abs(a)) for a in allowed):
            invented.append(n)
    if invented:
        shown = ", ".join(f"{n:g}" for n in invented[:5])
        problems.append(
            f"les nombres suivants ne viennent d'aucun résultat de tool : {shown}"
        )
    return problems


def _extract_steps(messages, attempt: int) -> list[dict]:
    results = {m.tool_call_id: _text(m.content) for m in messages if isinstance(m, ToolMessage)}
    return [
        {"tool": c["name"], "args": c["args"], "resultat": results.get(c["id"], ""), "tentative": attempt}
        for m in messages if isinstance(m, AIMessage) for c in m.tool_calls
    ]


def _final_answer(messages) -> str:
    final = next((m for m in reversed(messages) if isinstance(m, AIMessage) and not m.tool_calls), None)
    return _text(final.content) if final else ""


async def run_agent(question: str, thread_id: str = "default", llm=None, max_repairs: int = MAX_REPAIRS):
    """Pose une question à l'agent. Retourne (reponse, etapes).

    Repair loop : après chaque réponse, `_validate` cherche des problèmes (tool en erreur,
    réponse vide, chiffres inventés). S'il y en a, on les renvoie à l'agent dans le même
    thread (il garde donc le contexte) et on réessaie, jusqu'à `max_repairs` fois.
    Si le problème persiste, la réponse est renvoyée avec un avertissement.

    etapes : liste de dicts {tool, args, resultat, tentative} pour tous les tools appelés
    pendant CE tour (tentative 0 = 1re réponse, 1..3 = réparations).
    """
    if llm is None and not check_ollama():
        raise AgentError(
            f"Ollama est injoignable sur {OLLAMA_BASE_URL}. "
            f"Lance `ollama serve` puis `ollama pull {OLLAMA_MODEL}`."
        )
    # Client HTTP créé et fermé dans le loop courant (cf. build_llm)
    http_client = httpx.AsyncClient(timeout=120) if llm is None else None
    try:
        agent = await build_agent(llm or build_llm(http_client))
        config = {"configurable": {"thread_id": thread_id}, "recursion_limit": 25}
        state = await agent.aget_state(config)
        offset = len(state.values.get("messages", [])) if state.values else 0

        steps: list[dict] = []
        prompt = question
        answer = ""
        problems: list[str] = []
        for attempt in range(max_repairs + 1):
            try:
                result = await agent.ainvoke({"messages": [HumanMessage(prompt)]}, config=config)
            except Exception as e:  # noqa: BLE001
                if attempt == 0:
                    raise AgentError(f"Échec de l'agent : {e}") from e
                problems = [f"erreur pendant la réparation : {e}"]
                break
            new = result["messages"][offset:]
            offset = len(result["messages"])
            # la 1re entrée de `new` est notre HumanMessage (question ou consigne de réparation)
            attempt_steps = _extract_steps(new, attempt)
            steps += attempt_steps
            answer = _final_answer(new)
            # on valide avec TOUS les résultats du tour : une réparation peut s'appuyer sur eux
            problems = _validate(question, answer, steps)
            if not problems:
                break
            prompt = (
                "[Auto-contrôle automatique] Ta réponse précédente est refusée pour : "
                + " ; ".join(problems)
                + ". Corrige : rappelle les tools nécessaires avec des arguments valides "
                "(AAAA-MM-JJ, colonnes de describe_dataset) puis réponds en n'utilisant que "
                "les chiffres renvoyés par les tools. Si la donnée n'existe pas, dis-le "
                "honnêtement. N'invente aucun chiffre."
            )
        if problems:
            answer = (answer or "Pas de réponse.") + (
                f"\n\n⚠️ Réponse non vérifiée après {max_repairs} tentative(s) de réparation : "
                + " ; ".join(problems)
            )
        return answer, steps
    finally:
        if http_client is not None:
            await http_client.aclose()
