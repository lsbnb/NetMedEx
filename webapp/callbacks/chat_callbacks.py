from __future__ import annotations

import logging
import os
import re
import threading
from pathlib import Path

import dash
from dash import ALL, Input, Output, State, dcc, html, no_update
import networkx as nx

from webapp.callbacks.graph_utils import load_graph_cached
from webapp.chat_scope import (read_chat_scope, write_chat_scope, scope_signature,
                               restrict_graph_to_scope, ChatTurnLock, history_transaction)
from webapp.chat_backend import build_project_session
from webapp.chat_language import (chat_label, default_questions, infer_display_language,
                                  research_language, resolve_reply_language)
from webapp.research_report import ARCHIVE, records, report_html
from webapp.utils import SessionPathError, resolve_session_savepath

logger = logging.getLogger(__name__)

# Local stores for chat state (keyed by graph path)
_sessions: dict[str, dict] = {}

# Guards _rebuild_chat_session_from_graph so two near-simultaneous requests for a
# session missing from _sessions (e.g. the main chat panel and the expanded modal
# both firing right after a server restart wiped it) never construct a fresh
# AbstractRAG/ChromaDB EphemeralClient concurrently -- observed live to corrupt
# both attempts ('RustBindingsAPI' object has no attribute 'bindings', then
# 'ephemeral', within the same second) rather than merely being redundant work.
# One process-wide lock rather than one per graph path: rebuilds are rare (only
# right after a restart) and briefly serializing two *different* sessions'
# rebuilds is a non-issue, whereas a per-path lock registry would itself need
# its own guard against concurrent creation.
_session_rebuild_lock = threading.Lock()

COMMUNITY_NODE_PATTERN = re.compile(r"^c\d+$")


def require_scope(path, expected):
    try:
        if expected and scope_signature(read_chat_scope(path)) == expected:
            return
    except (OSError, ValueError):
        logger.warning("Cannot verify current evidence scope")
    _sessions.pop(path, None)
    raise dash.exceptions.PreventUpdate


def _resolve_savepath(session_data):
    return resolve_session_savepath(session_data)


_VIEW_SYNTHESIS_TEMPLATES: dict[str, tuple[str, str]] = {
    "Traditional Chinese": (
        "請根據目前畫面上精選的子網路（所有可見節點、方向性路徑、橋接路徑與對應文獻），"
        "以不重複的精簡報告結構直接回答我的研究問題：「{question}」。"
        "請先給出 2–3 句核心結論，接著用一張證據分級表清楚區分「多篇原始研究共識／單篇實驗研究／臨床研究／綜述文獻」，"
        "並聚焦指出最關鍵的 1–2 個調控機制與最值得驗證的實驗假說（各段落切勿重複貼上相同內容）。",
        "請根據目前畫面上精選的子網路（所有可見節點、方向性路徑、橋接路徑與對應文獻），"
        "以不重複的精簡報告結構先給出 2–3 句核心結論，再用證據分級表區分多篇原始研究共識與單篇／綜述證據，"
        "並聚焦提出最關鍵的 1–2 個調控機制與最值得驗證的實驗假說。",
    ),
    "Japanese": (
        "現在表示中の精選サブネットワーク（すべての表示ノード、方向性経路、ブリッジ経路、対応文献）に基づき、"
        "重複のない簡潔なレポート構成で私の研究課題「{question}」に直接回答してください。"
        "まず2〜3文で核心的結論を述べ、次に「複数の原著研究によるコンセンサス／単一実験研究／臨床研究／総説」を"
        "明確に区別したエビデンス分類表を示し、最も重要な1〜2の制御メカニズムと検証価値の高い実験仮説に焦点を当ててください"
        "（セクション間で同じ内容を繰り返さないでください）。",
        "現在表示中の精選サブネットワーク（すべての表示ノード、方向性経路、ブリッジ経路、対応文献）に基づき、"
        "重複のない簡潔なレポート構成でまず2〜3文の核心的結論を述べ、次に複数の原著研究によるコンセンサスと単一研究／総説を"
        "区別したエビデンス分類表を示し、最も重要な1〜2の制御メカニズムと検証価値の高い実験仮説を提案してください。",
    ),
    "Korean": (
        "현재 화면에 표시된 선별 서브네트워크(모든 표시 노드, 방향성 경로, 브리지 경로 및 해당 문헌)를 바탕으로, "
        "중복 없는 간결한 보고서 형식으로 제 연구 질문 「{question}」에 직접 답변해 주세요. "
        "먼저 2–3문장으로 핵심 결론을 제시하고, 이어서 '복수 원저 연구 합의 / 단일 실험 연구 / 임상 연구 / 종설'을 "
        "명확히 구분한 근거 등급표를 작성한 뒤, 가장 핵심적인 1–2개 조절 기전과 검증 가치가 가장 높은 실험 가설에 초점을 맞춰 주세요"
        "(섹션 간 동일 내용을 반복하지 마세요).",
        "현재 화면에 표시된 선별 서브네트워크(모든 표시 노드, 방향성 경로, 브리지 경로 및 해당 문헌)를 바탕으로, "
        "중복 없는 간결한 보고서 형식으로 2–3문장의 핵심 결론, 복수 원저 연구 합의와 단일/종설 근거를 구분한 근거 등급표, "
        "그리고 가장 핵심적인 1–2개 조절 기전과 우선 검증 실험 가설을 제시해 주세요.",
    ),
    "Spanish": (
        "Con base en la subred curada mostrada actualmente (todos los nodos visibles, rutas direccionales, "
        "puentes y artículos de respaldo), responda de forma concisa y sin repetir hallazgos entre secciones "
        "a mi pregunta de investigación original: \"{question}\". Comience con una conclusión central de 2–3 frases, "
        "incluya una tabla compacta de niveles de evidencia que distinga consenso de múltiples estudios originales, "
        "estudio experimental único, estudio clínico y solo revisión, y destaque los 1–2 mecanismos reguladores principales "
        "con las hipótesis experimentales más prioritarias.",
        "Con base en la subred curada mostrada actualmente (todos los nodos visibles, rutas direccionales, "
        "puentes y artículos de respaldo), sintetice un informe conciso y sin redundancias: comience con una conclusión "
        "central de 2–3 frases, incluya una tabla de niveles de evidencia (consenso de múltiples estudios originales vs. "
        "estudio único vs. clínico vs. solo revisión) y destaque los 1–2 mecanismos reguladores principales y las hipótesis "
        "experimentales prioritarias.",
    ),
    "French": (
        "Sur la base du sous-réseau sélectionné actuellement affiché (tous les nœuds visibles, voies directionnelles, "
        "ponts et articles justificatifs), répondez de manière concise et sans répétition entre les sections à ma question "
        "de recherche initiale : « {question} ». Commencez par une conclusion clé en 2–3 phrases, incluez un tableau synthétique "
        "des niveaux de preuve distinguant consensus de plusieurs études originales, étude expérimentale unique, étude clinique "
        "et revue uniquement, et mettez en évidence les 1–2 mécanismes régulateurs majeurs ainsi que les hypothèses expérimentales prioritaires.",
        "Sur la base du sous-réseau sélectionné actuellement affiché (tous les nœuds visibles, voies directionnelles, "
        "ponts et articles justificatifs), synthétisez un rapport concis sans redondance : commencez par une conclusion clé en "
        "2–3 phrases, incluez un tableau des niveaux de preuve (consensus de plusieurs études originales vs étude unique vs "
        "clinique vs revue) et soulignez les 1–2 mécanismes régulateurs majeurs ainsi que les hypothèses expérimentales prioritaires.",
    ),
    "English": (
        "Based on the currently displayed curated subnetwork (all visible nodes, directional pathways, "
        "bridges, and supporting papers), answer my original research question concisely without repeating "
        "findings across sections: \"{question}\". Start with a 2–3 sentence core takeaway, include the "
        "compact evidence-tier summary table distinguishing multi-study original research consensus vs. "
        "single-study vs. clinical vs. review-only evidence, and highlight the top 1–2 regulatory mechanisms "
        "with the highest-priority experimental validation hypotheses.",
        "Based on the currently displayed curated subnetwork (all visible nodes, directional pathways, "
        "bridges, and supporting papers), synthesize a non-redundant report: start with a 2–3 sentence "
        "core takeaway, include the evidence-tier summary table distinguishing multi-study original research "
        "consensus vs. single-study vs. clinical vs. review-only evidence, and highlight the top 1–2 regulatory "
        "mechanisms and highest-priority experimental validation hypotheses.",
    ),
}


def _research_question(graph, fallback=None):
    """Prefer the recorded question to a translated or optimized search query."""
    meta = graph.graph
    for value in ((meta.get("build_provenance") or {}).get("user_query"),
                  meta.get("query"), meta.get("question"), fallback):
        if value and str(value).strip():
            return str(value).strip()
    return ""


def _view_synthesis_request(search_query, session_data, session_language):
    """Prepare the prompt inside the running turn so the wave covers graph loading."""
    original_q = str(search_query or "").strip()
    graph_lang = ""
    try:
        savepath = resolve_session_savepath(session_data)
        if savepath and os.path.exists(savepath.get("graph", "")):
            G = load_graph_cached(savepath["graph"])
            graph_lang = str(G.graph.get("language") or "").strip()
            original_q = _research_question(G, original_q)
    except Exception:
        pass

    lang = research_language(original_q, graph_lang, session_language)
    return _build_view_synthesis_prompt(original_q, lang), lang


def _turn_view(mode, synthesis, visible, snapshot):
    """Only explicit view analysis may attach canvas evidence or a saved view."""
    if not synthesis and mode != "explore":
        return None, None
    return (visible if isinstance(visible, dict) else None,
            snapshot if isinstance(snapshot, dict) else None)


def _turn_context(mode, synthesis, scope, view, graph, cited):
    """Freeze the inputs offered at send time, separately from cited evidence."""
    mode = "discovery" if mode == "discovery" else "explore" if synthesis or mode == "explore" else "focused"
    context = {"mode": mode, "literature": scope["scope"], "cited": len(set(cited or []))}
    if synthesis:
        context["synthesis"] = True
    if scope["scope"] == "subnetwork":
        context["articles"] = len(set(scope["pmids"]))
    elif graph is not None:
        context["articles"] = len(graph.graph.get("pmid_title") or {}) or None
    if view:
        paths = view.get("selected_paths") or []
        context.update(nodes=len(view.get("visible") or []), paths=len(paths))
        if view.get("active_edge_pairs") is not None:
            context["edges"] = len(view["active_edge_pairs"])
        if len(paths) == 1 and graph is not None:
            raw = paths[0].get("raw") or []
            context["route"] = [str(graph.nodes[n].get("name", n)) if n in graph else str(n) for n in raw]
    return context


def _build_view_synthesis_prompt(original_q: str, lang: str) -> str:
    """Build a localized view-synthesis prompt matching the research query language."""
    norm_lang = (lang or "").strip() or "English"
    templates = _VIEW_SYNTHESIS_TEMPLATES.get(norm_lang)
    if templates is None:
        with_q, without_q = _VIEW_SYNTHESIS_TEMPLATES["English"]
        body = with_q.format(question=original_q) if original_q else without_q
        return f"{body} Respond in {norm_lang}." if norm_lang != "English" else body
    with_q, without_q = templates
    return with_q.format(question=original_q) if original_q else without_q


def _abstract_documents_from_graph(
    G,
    *,
    limit: int | None = None,
    pmid_filter: set[str] | None = None,
):
    import datetime

    from netmedex.rag import AbstractDocument
    from netmedex.utils import calculate_citation_weight

    pmid_abstracts = G.graph.get("pmid_abstract", {}) or {}
    pmid_titles = G.graph.get("pmid_title", {}) or {}
    pmid_metadata = G.graph.get("pmid_metadata", {}) or {}
    current_year = datetime.datetime.now().year

    weighted_pmids = []
    for raw_pmid in pmid_abstracts:
        pmid = str(raw_pmid)
        if pmid_filter is not None and pmid not in pmid_filter:
            continue
        meta = pmid_metadata.get(raw_pmid, pmid_metadata.get(pmid, {}))
        if not isinstance(meta, dict):
            meta = {}
        weight = calculate_citation_weight(
            meta.get("citation_count"), meta.get("date"), current_year
        )
        weighted_pmids.append((pmid, raw_pmid, weight))

    weighted_pmids.sort(key=lambda item: item[2], reverse=True)
    if limit is not None:
        weighted_pmids = weighted_pmids[:limit]

    documents = []
    for pmid, raw_pmid, weight in weighted_pmids:
        meta = pmid_metadata.get(raw_pmid, pmid_metadata.get(pmid, {}))
        meta = meta if isinstance(meta, dict) else {}
        documents.append(
            AbstractDocument(
                pmid=pmid,
                title=str(
                    pmid_titles.get(raw_pmid, pmid_titles.get(pmid, f"PMID {pmid}"))
                    or f"PMID {pmid}"
                ),
                abstract=str(pmid_abstracts.get(raw_pmid, pmid_abstracts.get(pmid, "")) or ""),
                entities=[],
                edges=[],
                weight=weight,
                pub_date=meta.get("date"),
                citation_count=meta.get("citation_count"),
                study_category=meta.get("study_category"),
            )
        )
    return documents


def _extract_topology_paths_from_response(
    G,
    response: dict,
    cited_pmids: list[str] | set[str] | None = None,
    search_query: str | None = None,
) -> list[dict]:
    """
    Extract or synthesize topology path records for Cytoscape highlighting.
    Ensures that whenever Chat responds, relevant network topology is surfaced
    including paths explicitly stated in Layer 2 (Hypothesis / Graph Path) and
    Layer 3 (Causal Mechanism / Causal Path), even if the initial retrieval didn't
    form a closed multi-hop mechanism chain.
    """
    existing_paths = list(response.get("twohop_paths", []) or [])
    if G is None or not hasattr(G, "nodes"):
        return existing_paths

    resp_text = str(response.get("message") or response.get("content") or "")
    synthesized_paths = []
    seen_path_tuples = set()

    def _edge_in_g(u_node, v_node):
        return G.has_edge(u_node, v_node) or G.has_edge(v_node, u_node)

    for p in existing_paths:
        p_nodes = p.get("path") or []
        if len(p_nodes) >= 2:
            if all(_edge_in_g(p_nodes[i], p_nodes[i + 1]) for i in range(len(p_nodes) - 1)):
                p_tuple = tuple(p_nodes)
                if p_tuple not in seen_path_tuples:
                    seen_path_tuples.add(p_tuple)
                    synthesized_paths.append(p)
        elif len(p_nodes) == 1 and G.has_node(p_nodes[0]):
            p_tuple = tuple(p_nodes)
            if p_tuple not in seen_path_tuples:
                seen_path_tuples.add(p_tuple)
                synthesized_paths.append(p)

    # Build quick lookup map: lowercase name/label/id/alias -> canonical node ID in G
    name_to_node = {}
    for n, data in G.nodes(data=True):
        nid_str = str(n).strip()
        name_to_node[nid_str.lower()] = nid_str
        if "name" in data and data["name"]:
            name_to_node[str(data["name"]).strip().lower()] = nid_str
        if "label" in data and data["label"]:
            name_to_node[str(data["label"]).strip().lower()] = nid_str
        for a in data.get("aliases") or []:
            if a:
                name_to_node[str(a).strip().lower()] = nid_str

    COMMON_SYNONYMS = {
        "阿茲海默症": "alzheimer",
        "阿茲海默": "alzheimer",
        "阿爾茨海默病": "alzheimer",
        "老年癡呆": "alzheimer",
        "神經炎症": "neuroinflammation",
        "神經發炎": "neuroinflammation",
        "三甲胺氧化物": "tmao",
        "氧化三甲胺": "tmao",
        "膽鹼": "choline",
        "乙醯膽鹼": "acetylcholine",
        "白藜蘆醇": "resveratrol",
        "認知衰退": "cognitive decline",
        "認知障礙": "cognitive decline",
        "tau蛋白": "tau",
        "tau 蛋白": "tau",
        "β澱粉樣蛋白": "abeta",
        "澱粉樣蛋白": "abeta",
        "aβ": "abeta",
    }

    def _resolve(term: str) -> str | None:
        clean = re.sub(r"[`\*_]", "", str(term)).strip().lower()
        if not clean:
            return None
        norm = COMMON_SYNONYMS.get(clean, clean)
        if norm in name_to_node:
            return name_to_node[norm]
        for k, real_id in name_to_node.items():
            if len(k) >= 3 and (k == norm or k in norm or norm in k):
                return real_id
        return None

    # 1. Parse explicit Graph Path / Causal Path lines from the response text
    if resp_text:
        path_line_regex = re.compile(
            r"(?:\*\*|\*|#|-)?\s*(?:Graph Path|圖譜路徑|Causal Path|因果路徑|Causal Chain|因果鏈|Path|路徑)[:：]\s*([^\n]+)",
            re.IGNORECASE,
        )
        for m in path_line_regex.finditer(resp_text):
            line = m.group(1).strip()
            parts = re.split(
                r"\s*(?:[—–―─－-]+\s*[\[\uFF3B\u3010][^\]\uFF3D\u3011\n]*[\]\uFF3D\u3011]\s*(?:→|->|⟶|[—–―─－-]+)|(?:←|<-|⟵)\s*[\[\uFF3B\u3010][^\]\uFF3D\u3011\n]*[\]\uFF3D\u3011]\s*[—–―─－-]+|→|⟶|->|←|⟵|<-|↔|⟷|<->|—[^-]*—>)\s*|\s+[—–―─－]\s+",
                line,
            )
            clean_parts = [re.sub(r"[`\*_]", "", p).strip() for p in parts if p.strip()]
            if len(clean_parts) >= 2:
                matched_nodes = []
                matched_names = []
                for p in clean_parts:
                    nid = _resolve(p)
                    if nid:
                        matched_nodes.append(nid)
                        matched_names.append(G.nodes[nid].get("name", p))
                if len(matched_nodes) >= 2:
                    # Validate if continuous walk or find shortest path
                    is_continuous_walk = all(
                        _edge_in_g(matched_nodes[i], matched_nodes[i + 1])
                        for i in range(len(matched_nodes) - 1)
                    )
                    if is_continuous_walk:
                        p_tuple = tuple(matched_nodes)
                        if p_tuple not in seen_path_tuples:
                            seen_path_tuples.add(p_tuple)
                            synthesized_paths.append({
                                "path": matched_nodes,
                                "names": matched_names,
                                "hop_count": len(matched_nodes) - 1,
                                "score": 1.0,
                                "source": "text_hypothesis",
                            })
                    else:
                        # Sub-segments or shortest paths in G between matched nodes
                        for i in range(len(matched_nodes) - 1):
                            u, v = matched_nodes[i], matched_nodes[i + 1]
                            if _edge_in_g(u, v):
                                p_tuple = (u, v)
                                if p_tuple not in seen_path_tuples:
                                    seen_path_tuples.add(p_tuple)
                                    synthesized_paths.append({
                                        "path": [u, v],
                                        "names": [matched_names[i], matched_names[i + 1]],
                                        "hop_count": 1,
                                        "score": 0.9,
                                        "source": "text_hypothesis_valid_segment",
                                    })
                            elif nx.has_path(G, u, v):
                                sp = nx.shortest_path(G, u, v)
                                if len(sp) <= 4:
                                    p_tuple = tuple(sp)
                                    if p_tuple not in seen_path_tuples:
                                        seen_path_tuples.add(p_tuple)
                                        synthesized_paths.append({
                                            "path": sp,
                                            "names": [G.nodes[n].get("name", str(n)) for n in sp],
                                            "hop_count": len(sp) - 1,
                                            "score": 0.95,
                                            "source": "text_hypothesis_bridged",
                                        })

        # 2. Parse bullet arrow expressions: `A` —[...]→ `B` or - A → B:
        bullet_regex = re.compile(
            r"(?:•|\*|-)\s*[`\*]{0,2}([^`\*:\n—→\-]+)[`\*]{0,2}\s*(?:—\[[^\]]*\]→|—[^-]*—>|→|->)\s*[`\*]{0,2}([^`\*:\n—→\-]+)[`\*]{0,2}"
        )
        for m in bullet_regex.finditer(resp_text):
            n1_raw, n2_raw = m.group(1).strip(), m.group(2).strip()
            n1_id = _resolve(n1_raw)
            n2_id = _resolve(n2_raw)
            if n1_id and n2_id and n1_id != n2_id:
                if _edge_in_g(n1_id, n2_id):
                    p_tuple = (n1_id, n2_id)
                    if p_tuple not in seen_path_tuples:
                        seen_path_tuples.add(p_tuple)
                        synthesized_paths.append({
                            "path": [n1_id, n2_id],
                            "names": [G.nodes[n1_id].get("name", n1_raw), G.nodes[n2_id].get("name", n2_raw)],
                            "hop_count": 1,
                            "score": 0.9,
                            "source": "text_finding",
                        })
                elif nx.has_path(G, n1_id, n2_id):
                    sp = nx.shortest_path(G, n1_id, n2_id)
                    if len(sp) <= 4:
                        p_tuple = tuple(sp)
                        if p_tuple not in seen_path_tuples:
                            seen_path_tuples.add(p_tuple)
                            synthesized_paths.append({
                                "path": sp,
                                "names": [G.nodes[n].get("name", str(n)) for n in sp],
                                "hop_count": len(sp) - 1,
                                "score": 0.95,
                                "source": "text_finding_bridged",
                            })

    # 3. If no paths yet, map edges supported by cited PMIDs to 1-hop topology paths
    if not synthesized_paths:
        pmid_set = set(str(p) for p in (cited_pmids or response.get("sources") or []))
        seen_node_pairs = set()
        if pmid_set:
            for u, v, data in G.edges(data=True):
                edge_pmids = data.get("pmids") or []
                if isinstance(edge_pmids, str):
                    edge_pmids = [edge_pmids]
                elif isinstance(edge_pmids, (set, tuple)):
                    edge_pmids = list(edge_pmids)

                if any(str(p) in pmid_set for p in edge_pmids):
                    pair = tuple(sorted([str(u), str(v)]))
                    if pair not in seen_node_pairs:
                        seen_node_pairs.add(pair)
                        u_name = G.nodes[u].get("name", str(u)) if G.has_node(u) else str(u)
                        v_name = G.nodes[v].get("name", str(v)) if G.has_node(v) else str(v)
                        synthesized_paths.append({
                            "path": [str(u), str(v)],
                            "names": [u_name, v_name],
                            "hop_count": 1,
                            "score": 1.0,
                            "edge_id": data.get("id"),
                            "source": "citation_support",
                        })
                    if len(synthesized_paths) >= 20:
                        break

    # 4. If still no paths, check query-relevant entities
    if not synthesized_paths and search_query:
        query_lower = search_query.lower()
        matched_nodes = []
        for n, data in G.nodes(data=True):
            n_name = str(data.get("name", n)).lower()
            if len(n_name) >= 3 and n_name in query_lower:
                matched_nodes.append((n, data.get("name", str(n))))
                if len(matched_nodes) >= 10:
                    break
        for n, n_name in matched_nodes:
            neighbors = list(G.neighbors(n))
            if neighbors:
                nb = neighbors[0]
                nb_name = G.nodes[nb].get("name", str(nb)) if G.has_node(nb) else str(nb)
                edge_data = G.get_edge_data(n, nb) or {}
                synthesized_paths.append({
                    "path": [str(n), str(nb)],
                    "names": [n_name, nb_name],
                    "hop_count": 1,
                    "score": 0.8,
                    "edge_id": edge_data.get("id"),
                    "source": "query_context",
                })
            else:
                synthesized_paths.append({
                    "path": [str(n)],
                    "names": [n_name],
                    "hop_count": 0,
                    "source": "query_context",
                    "score": 0.8,
                })

    return synthesized_paths


def _initialize_llm_from_callback_state(
    *,
    llm_provider,
    openai_api_key=None,
    openai_model=None,
    openai_custom_model=None,
    google_api_key=None,
    google_model=None,
    google_safety_setting=None,
    llm_base_url=None,
    llm_model=None,
    openrouter_api_key=None,
    openrouter_model=None,
    openrouter_custom_model=None,
    nvidia_api_key=None,
    nvidia_nim_base_url=None,
    nvidia_model=None,
    groq_api_key=None,
    groq_model=None,
    groq_custom_model=None,
    anthropic_api_key=None,
    anthropic_model=None,
    anthropic_custom_model=None,
):
    from webapp.llm import initialize_llm_client_from_settings, llm_client

    return initialize_llm_client_from_settings(
        llm_client,
        provider=llm_provider,
        openai_api_key=openai_api_key,
        openai_model=openai_model,
        openai_custom_model=openai_custom_model,
        google_api_key=google_api_key,
        google_model=google_model,
        google_safety_setting=google_safety_setting,
        local_base_url=llm_base_url,
        local_model=llm_model,
        openrouter_api_key=openrouter_api_key,
        openrouter_model=openrouter_model,
        openrouter_custom_model=openrouter_custom_model,
        nvidia_api_key=nvidia_api_key,
        nvidia_nim_base_url=nvidia_nim_base_url,
        nvidia_model=nvidia_model,
        groq_api_key=groq_api_key,
        groq_model=groq_model,
        groq_custom_model=groq_custom_model,
        anthropic_api_key=anthropic_api_key,
        anthropic_model=anthropic_model,
        anthropic_custom_model=anthropic_custom_model,
    )


def _resolve_chat_llm_client(
    default_client,
    *,
    override_enabled,
    main_provider=None,
    override_provider=None,
    override_api_key=None,
    override_model=None,
    override_custom_model=None,
    override_base_url=None,
):
    """Return the LLM client Chat generation should use for this turn.

    `default_client` is the shared global `llm_client` singleton also used for
    graph-building extraction -- returning it unchanged (the default) preserves
    today's behavior exactly. When the "Chat Model Override" toggle is enabled,
    build a brand-new, independent `LLMClient()` instead of reusing/reinitializing
    the shared singleton, so the override doesn't clobber the build-time client's
    configuration for other in-flight uses of it.

    `override_provider` empty (its "Same as main provider" option) or equal to
    `main_provider` means only the model differs -- reuse `default_client`'s
    already-resolved api_key/base_url instead of requiring the user to retype a
    key they already entered in the main LLM config above.

    `override_model` is the fetched-models dropdown's value; when it's the
    sentinel "custom" (either because the user typed a model the fetch didn't
    return, or because the provider was never fetched at all), `override_custom_model`
    is used instead. Resolved here rather than left to
    `initialize_llm_client_from_settings`'s per-provider `*_custom_model` kwargs,
    since not every provider branch there supports that indirection (google/nvidia/
    local don't) -- this dropdown is shared across all providers, so it must behave
    the same way for all of them.
    """
    if "enabled" not in (override_enabled or []):
        return default_client

    from webapp.llm import LLMClient, initialize_llm_client_from_settings

    resolved_model = (
        override_custom_model if override_model == "custom" else override_model
    )
    normalized_main = (main_provider or "openai").strip().lower()
    normalized_override = (override_provider or "").strip().lower()
    is_same_provider = not normalized_override or normalized_override == normalized_main

    chat_client = LLMClient()
    if is_same_provider and not override_api_key:
        # Reuse the build client's already-resolved credentials; only the model
        # (and possibly nothing else) differs, so there's nothing new to enter.
        chat_client.initialize_client(
            provider=normalized_main,
            api_key=default_client.api_key,
            base_url=default_client.base_url,
            model=resolved_model or default_client.model,
        )
        return chat_client

    effective_provider = normalized_override or normalized_main
    initialize_llm_client_from_settings(
        chat_client,
        provider=effective_provider,
        openai_api_key=override_api_key,
        openai_model=resolved_model,
        google_api_key=override_api_key,
        google_model=resolved_model,
        local_base_url=override_base_url,
        local_model=resolved_model,
        openrouter_api_key=override_api_key,
        openrouter_model=resolved_model,
        nvidia_api_key=override_api_key,
        nvidia_nim_base_url=override_base_url,
        nvidia_model=resolved_model,
        groq_api_key=override_api_key,
        groq_model=resolved_model,
        anthropic_api_key=override_api_key,
        anthropic_model=resolved_model,
    )
    return chat_client


def _rebuild_chat_session_from_graph(savepath, llm_client, topic: str | None = None):
    import pathlib as _pathlib

    from netmedex.chat import ChatSession
    from netmedex.graph import load_graph
    from netmedex.graph_rag import GraphRetriever
    from netmedex.rag import AbstractRAG

    scope = read_chat_scope(savepath["graph"])
    signature = scope_signature(scope)
    index_signature = scope_signature({"scope": scope["scope"], "pmids": scope.get("pmids", [])})
    G = restrict_graph_to_scope(load_graph(savepath["graph"]), scope)
    # A session restored after a reload may not know its search query; the
    # graph remembers it (chat falls back to it when a question names no entity).
    topic = _research_question(G, topic) or None
    project = build_project_session(G, llm_client, topic)
    if project:
        session, rag_system = project
        documents = rag_system.documents
    else:
        documents = _abstract_documents_from_graph(G)
        if not documents:
            raise ValueError("No abstracts available in graph file")

        # Persisted next to the session's graph: a session restored after a
        # server restart reloads its index instead of re-embedding every abstract.
        rag_system = AbstractRAG(
            llm_client,
            persist_directory=str(_pathlib.Path(savepath["graph"]).parent / f"rag_index_{index_signature}"),
        )
        rag_system.index_abstracts(documents, reuse_persisted=True)
        _prune_rag_indexes(_pathlib.Path(savepath["graph"]).parent, keep=f"rag_index_{index_signature}")
        graph_retriever = GraphRetriever(G, node_rag=None)
        session = ChatSession(
            rag_system,
            llm_client,
            graph_retriever=graph_retriever,
            topic=topic or "biomedical research",
        )

    # Seed session language from the graph's query before loading persisted history
    # so brand-new non-English sessions match the search query immediately.
    graph_lang = research_language(_research_question(G, topic), G.graph.get("language"))
    if hasattr(session, "session_language"):
        session.session_language = graph_lang

    # Try to load chat history from disk
    history_file = _pathlib.Path(savepath["graph"]).parent / "chat_history.json"
    session.load_from_file(str(history_file))

    _sessions[savepath["graph"]] = {
        "session": session,
        "rag": rag_system,
        "rebuilt_from_graph": True,
        "scope_signature": signature,
        "query_language": getattr(session, "session_language", "English"),
    }
    logger.info(
        "Rebuilt chat session from graph file: %s abstracts indexed",
        len(documents),
    )
    return _sessions[savepath["graph"]]


RAG_INDEXES_KEPT = 3


def _prune_rag_indexes(session_dir, keep: str) -> None:
    """Each chat scope (full network, or one selection) persists its own
    rag_index_<signature>; keep the current one and the most recently used
    others so switching between a few selections still reuses them."""
    import shutil

    current = session_dir / keep
    if current.is_dir():
        os.utime(current)  # reuse counts as use: reloading leaves its mtime unchanged
    others = sorted(
        (d for d in session_dir.glob("rag_index_*") if d.is_dir() and d.name != keep),
        key=lambda d: d.stat().st_mtime,
        reverse=True,
    )
    for stale in others[RAG_INDEXES_KEPT - 1:]:
        shutil.rmtree(stale, ignore_errors=True)
        logger.info("Removed stale chat index %s", stale)


_abstract_count_cache: dict[str, tuple[float, int]] = {}


def _graph_abstract_count(graph_path: str) -> int:
    """Abstracts in a session graph, cached per file version: the selection
    counter runs on every selection change and after every chat turn, and
    loading the whole graph pickle each time just to count them was wasted."""
    mtime = os.path.getmtime(graph_path)
    cached = _abstract_count_cache.get(graph_path)
    if cached and cached[0] == mtime:
        return cached[1]
    from netmedex.graph import load_graph

    count = len(load_graph(graph_path).graph.get("pmid_abstract", {}))
    _abstract_count_cache[graph_path] = (mtime, count)
    return count


def _mark_session_scope(graph_path: str, built_scope: str | None = None) -> None:
    """Record the on-disk chat scope a cached session was built for.

    send_message rebuilds any session whose recorded signature differs from
    chat_scope.json, so every path that stores a session must call this after
    writing the scope -- otherwise the first question discards the session
    (and a selection-focused session's focus nodes with it).

    built_scope: for callers that build a session without writing the scope
    (auto-initialisation always builds the full network), the scope actually
    built; the signature is recorded only if the saved scope is that one, so a
    saved selection still triggers a rebuild on the first question."""
    cached = _sessions.get(graph_path)
    if cached is None:
        return
    try:
        scope = read_chat_scope(graph_path)
    except (ValueError, OSError):
        cached.pop("scope_signature", None)
        return
    if built_scope is not None and scope["scope"] != built_scope:
        cached.pop("scope_signature", None)
        return
    cached["scope_signature"] = scope_signature(scope)


def _grounded_cited_pmids(text: str, sources=None, pmids_used=None) -> list[str]:
    """Return PMIDs cited in `text`, filtered to retrieved/verified PMIDs when available."""
    extracted = set(re.findall(r"(?i)PMID[:\s]\s*(\d{7,10})", text or "")) | set(
        re.findall(r"\[(\d{7,10})\]", text or "")
    )
    src_set = {str(p) for p in (sources or []) if p}
    used_set = {str(p) for p in (pmids_used or []) if p}
    allowed = used_set | src_set
    if allowed:
        return sorted((extracted & allowed) | src_set)
    return sorted(extracted)


def _pmid_titles(session) -> dict[str, str]:
    """PMID -> "Title (year)" from the session's indexed abstracts, for citation hover text."""
    docs = getattr(getattr(session, "rag", None), "documents", None) or {}
    out: dict[str, str] = {}
    for pmid, doc in docs.items():
        title = str(getattr(doc, "title", "") or "").strip()
        if not title or title == f"PMID {pmid}":
            continue
        year = re.search(r"\d{4}", str(getattr(doc, "pub_date", "") or ""))
        out[str(pmid)] = f"{title} ({year.group(0)})" if year else title
    return out


def _strip_message_suggestions(messages: list) -> list:
    """Remove .message-suggestions div from all rendered message components.

    Dash serialises component trees as nested dicts or Component instances.
    This walks the tree and removes any node whose className contains 'message-suggestions',
    so that only the *latest* assistant message shows its pill questions.
    """
    import copy

    def _strip(node):
        if node is None:
            return None

        # Handle dictionary representation (serialized by Dash)
        if isinstance(node, dict):
            props = node.get("props", {})
            cls = props.get("className", "") or ""
            if "message-suggestions" in cls:
                return None
            children = props.get("children")
            if isinstance(children, list):
                new_children = [c for c in (_strip(c) for c in children) if c is not None]
                return {**node, "props": {**props, "children": new_children}}
            elif children is not None:
                new_child = _strip(children)
                return {**node, "props": {**props, "children": new_child if new_child is not None else []}}
            return node

        # Handle Dash component instance
        cls = getattr(node, "className", "") or ""
        if "message-suggestions" in cls:
            return None

        node_copy = copy.copy(node)
        if hasattr(node_copy, "children") and node_copy.children is not None:
            children = node_copy.children
            if isinstance(children, list):
                node_copy.children = [c for c in (_strip(c) for c in children) if c is not None]
            else:
                new_child = _strip(children)
                node_copy.children = new_child if new_child is not None else []
        return node_copy

    return [_strip(m) for m in (messages or []) if m is not None]


# Helper to extract suggested questions from AI response.
# Helper to extract suggested questions from AI response.
# Relies on explicit [Q1:] / [Q2:] / [Q3:] markers that the system
# prompt instructs the LLM to emit, while supporting localized variants
# (e.g. "[問題一：...]", "[建議問題 1: ...]", "[Question 1: ...]", "[Q1 - ...]")
# to prevent bare bracketed questions from leaking into the body where Markdown
# renders them as page-reloading reference links.
_CJK_NUMBERS = {
    "一": "1", "二": "2", "三": "3", "四": "4", "五": "5",
    "１": "1", "２": "2", "３": "3", "４": "4", "５": "5"
}

_LOCALIZED_QUESTION_MARKER = re.compile(
    r"(?:\[|\b)(?:\*\*)?(?:(?:建議|建议|推薦|推荐|後續|后续|追問|追问)?(?:問題|问题|質問|질문)|Question|Q)[^\S\r\n]*([1-5一二三四五１２３４５])(?:\*\*)?[^\S\r\n]*[:：.．、-][^\S\r\n]*",
    re.IGNORECASE,
)

_SUGGESTION_HEADER_PATTERN = re.compile(
    r"(?:\n|^)\s*(?:[-*•]|\d+\.)?\s*(?:#+\s*)?(?:Layer\s*5|建議(?:的)?(?:後續)?問題|推薦問題|建议(?:的)?(?:后续)?问题|推荐问题|提案された質問|권장\s*후속\s*질문|Suggested(?:\s+Follow-up)?\s+Questions?)[^\n]*",
    re.IGNORECASE,
)


def parse_suggestions(content, language=None):
    if not content:
        return [], ""

    def _default_questions(text: str) -> list[str]:
        return default_questions(language or infer_display_language(text))

    def _clean_questions(raw_list: list) -> list:
        suggestions: list = []
        seen: set = set()
        for q in raw_list:
            q = re.sub(r"\s+", " ", q).strip()
            # Strip markdown bolding, quotes, brackets, then a list marker
            # ("1. ", "2) ", "- ", "• "). Only a marker: a bare leading-digit
            # strip turned "5-HT receptors ..." into "HT receptors ..." and
            # "17β-estradiol ..." into "β-estradiol ...".
            q = re.sub(r"^[\s*_\[\]()\"'•]+|[\s*_\[\]()\"'-]+$", "", q)
            q = re.sub(r"^(?:\d{1,2}[.):]|[-•])\s+", "", q)
            q = re.sub(r"^[\s*_\[\]\"']+", "", q).strip()
            q = q.rstrip("?？.！!").strip()
            if language == "English" and any("\u4e00" <= c <= "\u9fff" for c in q):
                continue
            if language in ("Traditional Chinese", "Japanese", "Korean") and infer_display_language(q) != language:
                continue
            if q and len(q) > 3 and q.lower() not in seen:
                suggestions.append(q)
                seen.add(q.lower())
            if len(suggestions) >= 3:
                break
        return suggestions

    def _norm_marker(m):
        num = _CJK_NUMBERS.get(m.group(1), m.group(1))
        prefix = "[" if m.group(0).startswith("[") else ""
        return f"{prefix}Q{num}: "

    # 1. Normalize localized markers into uniform [Qn: ...
    normalized = _LOCALIZED_QUESTION_MARKER.sub(_norm_marker, content)

    # 2. Check for Q1 marker
    q1_pattern = r"(?:\*\*|)?\[?(?:\*\*|)?\bQ1\b[\]*]*\s*[:.][\]*:\s.-]*"
    q1_match = re.search(q1_pattern, normalized, re.IGNORECASE)

    if not q1_match:
        # Check if there is an explicit list under a suggested-question header
        header_pattern = r"(?:\n|^)[^\S\r\n]*(?:#+\s*)?(?:Layer\s*5|建議(?:的)?(?:後續)?問題|推薦問題|建议(?:的)?(?:后续)?问题|推荐问题|提案された質問|推奨フォローアップ質問|권장\s*후속\s*질문|Suggested(?:\s+Follow-up)?\s+Questions?)[^\n]*\n"
        h_match = re.search(header_pattern, normalized, re.IGNORECASE)
        if h_match:
            tail = normalized[h_match.end():]
            lines = [line.strip() for line in tail.split("\n") if line.strip()]
            list_items = []
            for line in lines:
                cleaned_line = re.sub(r"^(?:[-*•]|\d+\.)\s*", "", line).strip()
                cleaned_line = re.sub(r"^\[|\]$", "", cleaned_line).strip()
                if cleaned_line:
                    list_items.append(cleaned_line)
            cleaned = _clean_questions(list_items)
            if cleaned or list_items:
                before = normalized[:h_match.start()].rstrip()
                return cleaned or _default_questions(content), before
        return _default_questions(content), content

    cut = q1_match.start()

    # Check if bracketed format
    matched_text = q1_match.group(0)
    q1_idx = matched_text.lower().find("q1")
    has_leading_bracket = "[" in matched_text[:q1_idx]

    colon_match = re.search(r"[:.]", matched_text)
    colon_idx = colon_match.start() if colon_match else len(matched_text)
    has_bracket_before_colon = "]" in matched_text[:colon_idx]

    use_bracketed = has_leading_bracket and not has_bracket_before_colon

    before = normalized[:cut].rstrip()
    before = re.sub(
        r"\n[^\n]*(?:Layer\s*5|建議(?:的)?(?:後續)?問題|推薦問題|建议(?:的)?(?:后续)?问题|推荐问题|Suggested(?:\s+Follow-up)?\s+Questions?|"
        r"建議的問題|提案された質問|권장 후속 질문)[^\n]*$",
        "",
        before,
        flags=re.IGNORECASE,
    ).rstrip()
    before = re.sub(r"\n\s*[-*•\d.]+\s*$", "", before).rstrip()

    tail = normalized[cut:]

    if use_bracketed:
        raw_qs = re.findall(
            r"\[(?:\*\*)?Q\d+(?:\*\*)?\s*[:.]\s*(.*?)\]",
            tail,
            re.IGNORECASE | re.DOTALL,
        )
    else:
        marker_pattern = r"(?:\*\*|)?\[?(?:\*\*|)?\bQ\d+\b[\]*]*\s*[:.][\]*:\s.-]*"
        parts = re.split(marker_pattern, tail, flags=re.IGNORECASE)
        raw_qs = [p.strip() for p in parts if p.strip()]

    suggestions = _clean_questions(raw_qs)
    if not suggestions:
        suggestions = _default_questions(content)
    return suggestions, before


def callbacks(app):
    # Show progress bar when analysis starts, hide when children revert to original
    app.clientside_callback(
        """
        function(btn_children) {
            // If children contains a spinning icon, analysis is running → show progress bar
            var isRunning = false;
            if (Array.isArray(btn_children)) {
                for (var item of btn_children) {
                    if (item && item.props && item.props.className &&
                        item.props.className.indexOf('bi-spin') !== -1) {
                        isRunning = true;
                        break;
                    }
                }
            }
            var container = document.getElementById('chat-analyze-progress-container');
            if (container) {
                container.style.display = isRunning ? 'block' : 'none';
            }
            return [window.dash_clientside.no_update, isRunning ? true : window.dash_clientside.no_update];
        }
        """,
        [
            Output("chat-analyze-status-text", "children"),
            Output("analyze-selection-btn", "disabled", allow_duplicate=True),
        ],
        Input("analyze-selection-btn", "children"),
        prevent_initial_call=True,
    )

    @app.callback(
        [
            Output("chat-node-count", "children"),
            Output("chat-edge-count", "children"),
            Output("chat-abstract-count", "children"),
            Output("analyze-selection-btn", "disabled", allow_duplicate=True),
            Output("analyze-selection-btn", "children", allow_duplicate=True),
            Output("analyze-selection-btn", "color", allow_duplicate=True),
            Output("analyze-selection-btn", "outline", allow_duplicate=True),
            Output("floating-chat-scope-badge", "children", allow_duplicate=True),
            Output("floating-chat-scope-badge", "className", allow_duplicate=True),
        ],
        [
            # Use 'cy' as the ID for the actual Cytoscape component
            Input("cy", "selectedNodeData"),
            Input("cy", "selectedEdgeData"),
            Input("chat-scope-state", "data"),
            Input("chat-send-btn", "disabled"),
            # Fires when a graph is built/loaded/reset, so the stats bar shows the
            # full-network totals without waiting for a selection change.
            Input("total-stats", "data"),
        ],
        [
            State("current-session-path", "data"),
            State("cy", "elements"),
        ],
        prevent_initial_call=True,
    )
    def update_selection_count(
        selected_nodes,
        selected_edges,
        scope_state,
        is_sending,
        total_stats=None,
        session_data=None,
        elements=None,
    ):
        """
        Update selection count based on graph selection.
        Dynamically adapts the scope button and floating chat badge:
        - When nothing is selected & scope is full: Shows 'Scope: Full Network (Ready)' (disabled outline).
        - When nothing is selected & scope is subnetwork: Shows 'Reset to Full Network' (active outline).
        - When nodes/edges are selected: Shows 'Focus Chat on Selection (N)' (active primary).
        """
        if is_sending:
            return no_update, no_update, no_update, True, no_update, no_update, no_update, no_update, no_update

        # Guard: If elements list is explicitly empty (canvas has no network loaded), stats are 0
        totals = total_stats if isinstance(total_stats, dict) else {}
        # total-stats is written before the canvas receives its elements, so a
        # non-zero node total also counts as "network loaded".
        if elements is not None and not elements and not totals.get("nodes"):
            btn_children = [html.I(className="bi bi-globe me-2"), "Scope: No Network Loaded"]
            badge_children = [html.I(className="bi bi-globe me-1"), "No Network"]
            return "0", "0", "0", True, btn_children, "secondary", True, badge_children, "badge bg-secondary ms-2 small"

        # Filter out community nodes from count
        real_selected_nodes = []
        if selected_nodes:
            for node in selected_nodes:
                if "id" in node and COMMUNITY_NODE_PATTERN.match(node["id"]):
                    continue
                real_selected_nodes.append(node)

        if not selected_edges and not real_selected_nodes:
            if scope_state == "subnetwork":
                btn_children = [html.I(className="bi bi-arrow-counterclockwise me-2"), "Reset to Full Network"]
                badge_children = [html.I(className="bi bi-diagram-3-fill me-1"), "Sub-network"]
                return "—", "—", "—", False, btn_children, "info", True, badge_children, "badge bg-info ms-2 small"
            else:
                total_articles = 0
                if session_data:
                    try:
                        total_articles = _graph_abstract_count(_resolve_savepath(session_data)["graph"])
                    except Exception:
                        pass
                total_articles = total_articles or int(totals.get("articles") or 0)
                node_label = str(totals["nodes"]) if totals.get("nodes") else "All"
                edge_label = str(totals["edges"]) if totals.get("edges") else "All"
                article_label = str(total_articles) if total_articles > 0 else "All"
                btn_children = [html.I(className="bi bi-globe me-2"), "Scope: Full Network (Ready)"]
                badge_children = [html.I(className="bi bi-globe me-1"), "Full Network"]
                return node_label, edge_label, article_label, True, btn_children, "secondary", True, badge_children, "badge bg-secondary ms-2 small"

        node_count = len(real_selected_nodes)
        edge_count = len(selected_edges) if selected_edges else 0

        # Extract unique PMIDs from selected edges AND nodes
        pmids = set()
        if selected_edges:
            for edge in selected_edges or []:
                if isinstance(edge, dict) and "pmids" in edge:
                    edge_pmids = edge.get("pmids")
                    if isinstance(edge_pmids, (list, set, tuple)):
                        pmids.update(str(p) for p in edge_pmids if p)
                    elif isinstance(edge_pmids, str) and edge_pmids:
                        pmids.add(edge_pmids)

        if real_selected_nodes:
            for node in real_selected_nodes or []:
                if isinstance(node, dict) and "pmids" in node:
                    node_pmids = node.get("pmids")
                    if isinstance(node_pmids, (list, set, tuple)):
                        pmids.update(str(p) for p in node_pmids if p)
                    elif isinstance(node_pmids, str) and node_pmids:
                        pmids.add(node_pmids)

        article_count = len(pmids)
        btn_children = [html.I(className="bi bi-bullseye me-2"), f"Apply selection · {article_count} articles"]
        btn_disabled = article_count == 0
        badge_children = [html.I(className="bi bi-check-circle-fill me-1"), "Sub-network" if scope_state == "subnetwork" else "Full Network"]

        return str(node_count), str(edge_count), str(article_count), btn_disabled, btn_children, "primary", False, badge_children, "badge bg-primary ms-2 small"

    @app.callback(
        Output("chat-reset-scope-btn", "style"),
        Input("chat-scope-state", "data"),
    )
    def show_full_network_reset(scope):
        return {"display": "block" if scope == "subnetwork" else "none"}

    app.clientside_callback(
        """function(token, clear) {
            window.nexiaSession = token;
            return null;
        }""",
        Output("nexia-turn-result", "data", allow_duplicate=True),
        Input("current-session-path", "data"),
        Input("clear-chat-btn", "n_clicks"),
        prevent_initial_call=True,
    )

    @app.callback(
        Output("nexia-timeline-title", "children"),
        Output("nexia-timeline", "children"),
        Input("current-session-path", "data"),
        Input("nexia-history-refresh", "data"),
        Input("chat-scope-state", "data"),
    )
    def research_timeline(token, _refresh=None, _scope=None):
        from webapp.research_report import versions
        from webapp.timeline import conversation_evolution, render_timeline

        if token:
            try:
                path = _resolve_savepath(token)["graph"]
                graph = load_graph_cached(path)
                rows = records(path)
                current = len(graph.graph.get("supplement_rounds") or [])
                return render_timeline(graph, conversation_evolution(rows, versions(path, rows), current))
            except (SessionPathError, OSError, ValueError):
                logger.warning("Unable to load NEXIA timeline")
        return "Research timeline", "Open a network to begin."

    @app.callback(Output("nexia-original-text", "children"), Input("current-session-path", "data"))
    def original_question(token):
        if token:
            try:
                graph = load_graph_cached(_resolve_savepath(token)["graph"])
                return _research_question(graph) or "No research question was saved with this graph."
            except (SessionPathError, OSError):
                pass
        return "Open a network to begin."

    def render_messages(rows, titles=None):
        from webapp.components.chat import create_message_component

        messages = []
        for i, row in enumerate(rows):
            text = row.get("full_content") or row["content"]
            language = row.get("language") or infer_display_language(text)
            if row["role"] == "user" and i + 1 < len(rows) and rows[i + 1]["role"] == "assistant":
                continue  # Render the pair together when we reach its reply.
            paired = row["role"] == "assistant" and i > 0 and rows[i - 1]["role"] == "user"
            question = rows[i - 1] if paired else {}
            prompt = question.get("full_content") or question.get("content", "")
            suggestions = []
            if row["role"] == "assistant":
                suggestions, text = parse_suggestions(text, language=language)
            component = create_message_component(
                row["role"], text, row.get("sources"), msg_id=row.get("msg_id"),
                suggestions=suggestions if i == len(rows)-1 else [],
                language=language, paths=row.get("paths"),
                research_question=prompt, view_snapshot=row.get("view_snapshot"), pmid_titles=titles,
                view_scoped=bool(row.get("view_scoped")),
                turn_context=row.get("turn_context") or {},
            )
            if paired:
                component = create_message_component(
                    "user", prompt, msg_id=question.get("msg_id") or f"history-{i}",
                    language=question.get("language") or language,
                    view_snapshot=question.get("view_snapshot"), reply=component,
                )
            messages.append(component)
        return messages

    @app.callback(
        Output("chat-messages", "children", allow_duplicate=True),
        Output("chat-input-box", "value", allow_duplicate=True),
        Output("pending-view-snapshot", "data"),
        Output("chat-use-graph-network", "value"),
        Output("suggested-question-store", "data", allow_duplicate=True),
        Output("chat-scope-state", "data", allow_duplicate=True),
        Output("chat-session-active", "data", allow_duplicate=True),
        Output("chat-status", "children", allow_duplicate=True),
        Output("chat-input-box", "disabled", allow_duplicate=True),
        Output("chat-send-btn", "disabled", allow_duplicate=True),
        Output("clear-chat-btn", "style", allow_duplicate=True),
        Output("chat-context-banner", "children", allow_duplicate=True),
        Output("chat-context-banner", "style", allow_duplicate=True),
        Input("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def auto_initialize_chat(token):
        # Restore from the signed session even when the previous chat is visible.
        # Model and retrieval setup stay lazy until the next actual question.
        messages, scope, ready = [], "full", False
        try:
            if token:
                path = _resolve_savepath(token)["graph"]
                scope = read_chat_scope(path)["scope"]
                rows = records(path)
                titles = load_graph_cached(path).graph.get("pmid_title") if rows and Path(path).is_file() else None
                messages = render_messages(rows, titles)
                ready = True
        except Exception:
            logger.exception("Could not reopen NEXIA session")
        status = ("Subnetwork" if scope == "subnetwork" else "Full Network") if ready else ""
        return (messages, "", None, "focused", None, scope, ready, status, not ready,
                not ready, {"display": "block" if messages else "none"}, [], {"display": "none"})

    @app.callback(
        [
            Output("chat-session-active", "data", allow_duplicate=True),
            Output("chat-status", "children", allow_duplicate=True),
            Output("chat-input-box", "disabled", allow_duplicate=True),
            Output("chat-send-btn", "disabled", allow_duplicate=True),
            Output("clear-chat-btn", "style", allow_duplicate=True),
            Output("chat-context-banner", "children", allow_duplicate=True),
            Output("chat-context-banner", "style", allow_duplicate=True),
            Output("chat-messages", "children", allow_duplicate=True),
            Output("analyze-selection-btn", "children", allow_duplicate=True),
            Output("suggested-question-store", "data", allow_duplicate=True),
            Output("sidebar-panel-toggle", "active_tab", allow_duplicate=True),
            Output("twohop-highlight-paths", "data", allow_duplicate=True),
            Output("chat-scope-state", "data", allow_duplicate=True),
        ],
        [Input("analyze-selection-btn", "n_clicks"),
         Input("chat-reset-scope-btn", "n_clicks")],
        [
            State("cy", "selectedNodeData"),
            State("cy", "selectedEdgeData"),
            State("current-session-path", "data"),
            State("chat-scope-state", "data"),
            State("session-language", "data"),
            State("data-input", "value"),
            State("llm-provider-selector", "value"),
            State("openai-api-key-input", "value"),
            State("openai-model-selector", "value"),
            State("openai-custom-model-input", "value"),
            State("google-api-key-input", "value"),
            State("google-model-selector", "value"),
            State("google-safety-setting", "value"),
            State("llm-base-url-input", "value"),
            State("llm-model-input", "value"),
            State("openrouter-api-key-input", "value"),
            State("openrouter-model-selector", "value"),
            State("openrouter-custom-model-input", "value"),
            State("nvidia-api-key-input", "value"),
            State("nvidia-nim-base-url-input", "value"),
            State("nvidia-model-selector", "value"),
            State("groq-api-key-input", "value"),
            State("groq-model-selector", "value"),
            State("groq-custom-model-input", "value"),
            State("anthropic-api-key-input", "value"),
            State("anthropic-model-selector", "value"),
            State("anthropic-custom-model-input", "value"),
            State("chat-model-override-toggle", "value"),
            State("chat-override-provider", "value"),
            State("chat-override-api-key", "value"),
            State("chat-override-model", "value"),
            State("chat-override-custom-model", "value"),
            State("chat-override-base-url", "value"),
            State("pending-view-snapshot", "data"),
        ],
        running=[
            (Output("chat-reset-scope-btn", "disabled", allow_duplicate=True), True, False),
            (
                Output("analyze-selection-btn", "disabled", allow_duplicate=True),
                True,
                False,
            ),
            (
                Output("analyze-selection-btn", "children", allow_duplicate=True),
                [html.I(className="bi bi-arrow-repeat bi-spin me-2"), "Updating Scope..."],
                no_update,
            ),
        ],
        progress=[
            Output("chat-analyze-progress", "value"),
            Output("chat-analyze-status-text", "children"),
        ],
        background=True,
        cancel=[Input("current-session-path", "data")],
        prevent_initial_call=True,
    )
    def initialize_chat(
        set_progress,
        n_clicks,
        reset_clicks,
        selected_nodes,
        selected_edges,
        session_data,
        scope_state,
        session_language,
        search_query,
        llm_provider,
        openai_api_key,
        openai_model,
        openai_custom_model,
        google_api_key,
        google_model,
        google_safety_setting,
        llm_base_url,
        llm_model,
        openrouter_api_key,
        openrouter_model,
        openrouter_custom_model,
        nvidia_api_key,
        nvidia_nim_base_url,
        nvidia_model,
        groq_api_key,
        groq_model,
        groq_custom_model,
        anthropic_api_key,
        anthropic_model,
        anthropic_custom_model,
        chat_override_toggle,
        chat_override_provider,
        chat_override_api_key,
        chat_override_model,
        chat_override_custom_model,
        chat_override_base_url,
        pending_view_snapshot=None,
    ):
        logger.info("initialize_chat (MANUAL) triggered")
        global _sessions

        if not n_clicks and not reset_clicks:
            raise dash.exceptions.PreventUpdate

        if dash.callback_context.triggered_id == "chat-reset-scope-btn":
            selected_nodes, selected_edges = [], []

        analysis_lock = None
        try:
            import time

            from netmedex.chat import ChatSession
            from netmedex.graph import load_graph
            from netmedex.rag import AbstractDocument, AbstractRAG

            t0 = time.time()
            logger.info("Starting Chat Analysis...")
            reset_btn = no_update

            # Compact the diskcache WAL before starting so accumulated writes
            # from previous runs don't block set_progress() calls mid-callback.
            try:
                import sqlite3 as _sqlite3
                from pathlib import Path as _Path

                _wal_db = _Path(__file__).parent.parent / "cache" / "cache.db"
                if _wal_db.exists():
                    _wconn = _sqlite3.connect(str(_wal_db))
                    _wconn.execute("PRAGMA wal_checkpoint(PASSIVE)")
                    _wconn.close()
                    logger.debug("WAL checkpoint completed before initialize_chat")
            except Exception:
                pass

            try:
                savepath = _resolve_savepath(session_data)
            except SessionPathError:
                return (
                    False,
                    "❌ Error: Graph session data not found.",
                    True,
                    True,
                    {"display": "none"},
                    no_update,
                    {"display": "none"},
                    no_update,
                    reset_btn,
                    no_update,
                    no_update,
                    [],
                    scope_state,
                )

            llm_client = _initialize_llm_from_callback_state(
                llm_provider=llm_provider,
                openai_api_key=openai_api_key,
                openai_model=openai_model,
                openai_custom_model=openai_custom_model,
                google_api_key=google_api_key,
                google_model=google_model,
                google_safety_setting=google_safety_setting,
                llm_base_url=llm_base_url,
                llm_model=llm_model,
                openrouter_api_key=openrouter_api_key,
                openrouter_model=openrouter_model,
                openrouter_custom_model=openrouter_custom_model,
                nvidia_api_key=nvidia_api_key,
                nvidia_nim_base_url=nvidia_nim_base_url,
                nvidia_model=nvidia_model,
                groq_api_key=groq_api_key,
                groq_model=groq_model,
                groq_custom_model=groq_custom_model,
                anthropic_api_key=anthropic_api_key,
                anthropic_model=anthropic_model,
                anthropic_custom_model=anthropic_custom_model,
            )
            chat_llm_client = _resolve_chat_llm_client(
                llm_client,
                override_enabled=chat_override_toggle,
                main_provider=llm_provider,
                override_provider=chat_override_provider,
                override_api_key=chat_override_api_key,
                override_model=chat_override_model,
                override_custom_model=chat_override_custom_model,
                override_base_url=chat_override_base_url,
            )

            if not llm_client.client and not llm_client.anthropic_client:
                return (
                    False,
                    "❌ Error: LLM not configured. Please set your API key in Advanced Settings.",
                    True,
                    True,
                    {"display": "none"},
                    no_update,
                    {"display": "none"},
                    no_update,
                    reset_btn,
                    no_update,
                    no_update,
                    [],
                    scope_state,
                )

            # Load the graph to get abstracts
            if not os.path.exists(savepath["graph"]):
                return (
                    False,
                    "⚠️ Session expired. Please perform a new search.",
                    True,
                    True,
                    {"display": "none"},
                    no_update,
                    {"display": "none"},
                    no_update,
                    reset_btn,
                    no_update,
                    no_update,
                    [],
                    scope_state,
                )

            set_progress((5, "🔬 Loading graph..."))
            G = load_graph(savepath["graph"])
            t_load = time.time()
            logger.info(f"Graph loaded in {t_load - t0:.2f}s")

            # The input box may already contain a draft for another study.
            search_query = _research_question(G, search_query)
            history_path = Path(savepath["graph"]).with_name("chat_history.json")
            analysis_lock = ChatTurnLock(savepath["graph"])
            if not analysis_lock.acquire():
                raise dash.exceptions.PreventUpdate
            initial_scope = scope_signature(read_chat_scope(savepath["graph"]))

            effective_language = research_language(search_query, G.graph.get("language"), session_language)

            # Check if user clicked "Reset to Full Network" (no selection present)
            if not (selected_edges or selected_nodes):
                set_progress((30, "🌐 Restoring Full Network scope..."))
                documents = _abstract_documents_from_graph(G)
                rag_system = AbstractRAG(llm_client)
                rag_system.index_abstracts(documents)
                from netmedex.graph_rag import GraphRetriever
                graph_retriever = GraphRetriever(G, node_rag=None)
                session = ChatSession(
                    rag_system,
                    chat_llm_client,
                    graph_retriever=graph_retriever,
                    topic=search_query if search_query else "biomedical research overview",
                )
                session_id = savepath["graph"]
                if history_path.exists():
                    session.load_from_file(str(history_path))
                _sessions[session_id] = {
                    "session": session,
                    "rag": rag_system,
                    "query_language": effective_language,
                    "initial_language": effective_language,
                }
                context_banner = [
                    html.Div(
                        [
                            html.Span("🔍 Research Context: ", className="fw-bold"),
                            html.Span(f"Full Dataset Summary · '{search_query}'" if search_query else "Full Dataset Summary"),
                        ],
                        className="chat-context-query",
                    )
                ]
                reset_btn = [html.I(className="bi bi-globe me-2"), "Scope: Full Network (Ready)"]
                with history_transaction(session_id):
                    require_scope(session_id, initial_scope)
                    write_chat_scope(session_id)
                    _mark_session_scope(session_id)
                set_progress((100, "✅ Full Network restored!"))
                return (
                    True,
                    "🟢 Scope: Full Network restored (All abstracts indexed)",
                    False,
                    False,
                    {"display": "block"},
                    context_banner,
                    {"display": "block"},
                    no_update,
                    reset_btn,
                    None,
                    no_update,
                    [],
                    "full",
                )

            raw_id_to_node = {str(nid): (nid, data) for nid, data in G.nodes(data=True)}
            cy_id_to_raw_id = {
                str(data.get("_id")): str(nid)
                for nid, data in G.nodes(data=True)
                if data.get("_id")
            }
            label_to_raw_ids = {}
            for nid, data in G.nodes(data=True):
                label = str(data.get("name", "")).lower().strip()
                if label:
                    label_to_raw_ids.setdefault(label, []).append(str(nid))

            def _pmids_from_graph_node(node_payload: dict) -> list[str]:
                candidates = []
                for key in ("raw_node_id", "node_id"):
                    if node_payload.get(key):
                        candidates.append(str(node_payload[key]))
                if node_payload.get("id"):
                    candidates.append(cy_id_to_raw_id.get(str(node_payload["id"]), ""))
                name_key = (
                    str(node_payload.get("label") or node_payload.get("name") or "")
                    .lower()
                    .strip()
                )
                candidates.extend(label_to_raw_ids.get(name_key, []))

                seen = set()
                pmids = []
                for raw_id in candidates:
                    if not raw_id or raw_id in seen:
                        continue
                    seen.add(raw_id)
                    graph_node = raw_id_to_node.get(raw_id)
                    if not graph_node:
                        continue
                    node_pmids = graph_node[1].get("pmids", [])
                    if isinstance(node_pmids, str):
                        pmids.append(node_pmids)
                    else:
                        pmids.extend(str(p) for p in node_pmids)
                return pmids

            def _edge_pmids_from_graph(edge_payload: dict) -> list[str]:
                raw_source = edge_payload.get("source_raw_id")
                raw_target = edge_payload.get("target_raw_id")
                if not raw_source and edge_payload.get("source"):
                    raw_source = cy_id_to_raw_id.get(str(edge_payload["source"]))
                if not raw_target and edge_payload.get("target"):
                    raw_target = cy_id_to_raw_id.get(str(edge_payload["target"]))

                source_node = raw_id_to_node.get(str(raw_source or ""))
                target_node = raw_id_to_node.get(str(raw_target or ""))
                if source_node and target_node and G.has_edge(source_node[0], target_node[0]):
                    data = G.edges[source_node[0], target_node[0]]
                else:
                    source_name = str(edge_payload.get("source_name", "")).lower().strip()
                    target_name = str(edge_payload.get("target_name", "")).lower().strip()
                    data = None
                    for u in label_to_raw_ids.get(source_name, []):
                        for v in label_to_raw_ids.get(target_name, []):
                            u_node = raw_id_to_node.get(u)
                            v_node = raw_id_to_node.get(v)
                            if u_node and v_node and G.has_edge(u_node[0], v_node[0]):
                                data = G.edges[u_node[0], v_node[0]]
                                break
                        if data is not None:
                            break
                if not data:
                    return []
                if data.get("pmids"):
                    return [str(p) for p in data.get("pmids", [])]
                return [str(p) for p in data.get("relations", {}).keys()]

            # Extract PMIDs and build abstract documents
            pmid_data = {}
            for edge in selected_edges or []:
                edge_pmids = edge.get("pmids", []) or _edge_pmids_from_graph(edge)
                if isinstance(edge_pmids, str):
                    edge_pmids = [edge_pmids]

                for pmid in edge_pmids:
                    if pmid not in pmid_data:
                        pmid_data[pmid] = {"pmid": pmid, "edges": []}
                    pmid_data[pmid]["edges"].append(edge)

            # Extract PMIDs from nodes as well (to capture isolated entities)
            if selected_nodes:
                # Need to map node IDs back to graph nodes if selected_nodes doesn't have pmid info complete
                # But Cytoscape selectedNodeData should contain the data object
                for node in selected_nodes:
                    node_pmids = node.get("pmids", []) or _pmids_from_graph_node(node)
                    if isinstance(node_pmids, str):
                        node_pmids = [node_pmids]

                    for pmid in node_pmids:
                        if pmid not in pmid_data:
                            # Nodes don't have edge data, so we leave edges empty
                            pmid_data[pmid] = {"pmid": pmid, "edges": []}

            # Get abstracts and metadata from graph.
            # Normalise all keys to str so lookups never fail due to int/str mismatch
            # (the graph may store PMIDs as integers internally).
            pmid_abstracts = {
                str(k): v for k, v in (G.graph.get("pmid_abstract", {}) or {}).items()
            }
            pmid_titles = {str(k): v for k, v in (G.graph.get("pmid_title", {}) or {}).items()}
            pmid_metadata = {
                str(k): v for k, v in (G.graph.get("pmid_metadata", {}) or {}).items()
            }

            # Shared weighting utility
            import datetime

            from netmedex.utils import calculate_citation_weight

            current_year = datetime.datetime.now().year

            # Preflight diagnostic — log before indexing
            pmid_count = len(pmid_data)
            matched_abstract_count = sum(1 for p in pmid_data if p in pmid_abstracts)
            logger.info(
                "Preflight: selected_nodes=%s selected_edges=%s pmids=%s abstracts_matched=%s/%s",
                len(selected_nodes or []),
                len(selected_edges or []),
                pmid_count,
                matched_abstract_count,
                len(pmid_abstracts),
            )
            if matched_abstract_count < pmid_count:
                logger.warning(
                    "Only %s/%s selected PMIDs have abstracts in the graph; "
                    "%s PMID(s) will be indexed without abstract text.",
                    matched_abstract_count,
                    pmid_count,
                    pmid_count - matched_abstract_count,
                )

            # Build node ID → display name map so edge context uses readable names
            node_name_map = {str(nid): nd.get("name", str(nid)) for nid, nd in G.nodes(data=True)}

            def _resolve_edge(edge: dict) -> dict:
                """Replace raw node-hash source/target with human-readable names."""
                resolved = dict(edge)
                resolved["source"] = node_name_map.get(
                    str(edge.get("source", "")), edge.get("source", "Unknown")
                )
                resolved["target"] = node_name_map.get(
                    str(edge.get("target", "")), edge.get("target", "Unknown")
                )
                return resolved

            # Build AbstractDocument objects
            documents = []
            for pmid, data in pmid_data.items():
                title = pmid_titles.get(pmid, f"PMID {pmid}")
                abstract = pmid_abstracts.get(pmid, "Abstract not available.")

                # Priority weighting
                meta = pmid_metadata.get(pmid, {})
                weight = calculate_citation_weight(
                    meta.get("citation_count"), meta.get("date"), current_year
                )

                doc = AbstractDocument(
                    pmid=pmid,
                    title=title,
                    abstract=abstract,
                    entities=[],
                    edges=[_resolve_edge(e) for e in data["edges"]],
                    weight=weight,
                    pub_date=meta.get("date") if isinstance(meta, dict) else None,
                    citation_count=meta.get("citation_count") if isinstance(meta, dict) else None,
                    study_category=meta.get("study_category") if isinstance(meta, dict) else None,
                )
                documents.append(doc)

            if not documents:
                return (
                    False,
                    "❌ No abstracts found for selected edges.",
                    True,
                    True,
                    {"display": "none"},
                    no_update,
                    {"display": "none"},
                    no_update,
                    reset_btn,
                    no_update,
                    no_update,
                    [],
                    scope_state,
                )

            selected_scope = {"scope": "subnetwork", "pmids": [str(d.pmid) for d in documents]}
            G = restrict_graph_to_scope(G, selected_scope)
            set_progress((12, f"📄 Preparing {len(documents)} abstracts..."))

            # Selected nodes as raw graph ids (the session's focus, whichever
            # backend builds the session). Build label→raw_node_id lookup from the pickled graph.
            # Cytoscape element source/target use stable UUIDs, which differ from
            # the raw NetworkX node IDs used inside the graph — match by name instead.
            label_to_raw_id = {
                str(data.get("name", "")).lower().strip(): nid
                for nid, data in G.nodes(data=True)
                if data.get("name")
            }

            core_node_ids = set()
            if selected_nodes:
                for n in selected_nodes:
                    if COMMUNITY_NODE_PATTERN.match(str(n.get("id", ""))):
                        continue  # skip community nodes
                    raw_node_id = n.get("raw_node_id") or cy_id_to_raw_id.get(str(n.get("id", "")))
                    if raw_node_id and str(raw_node_id) in raw_id_to_node:
                        core_node_ids.add(raw_id_to_node[str(raw_node_id)][0])
                        continue
                    name_key = str(n.get("label", n.get("name", ""))).lower().strip()
                    if name_key in label_to_raw_id:
                        core_node_ids.add(label_to_raw_id[name_key])
            if selected_edges:
                for e in selected_edges:
                    for raw_field in ("source_raw_id", "target_raw_id"):
                        raw_node_id = e.get(raw_field)
                        if raw_node_id and str(raw_node_id) in raw_id_to_node:
                            core_node_ids.add(raw_id_to_node[str(raw_node_id)][0])
                    for name_field in ("source_name", "target_name"):
                        name_key = str(e.get(name_field, "")).lower().strip()
                        if name_key in label_to_raw_id:
                            core_node_ids.add(label_to_raw_id[name_key])

            project = build_project_session(
                G, chat_llm_client, search_query if search_query else "biomedical research"
            )
            if project is None:
                # Initialize RAG system
                import re as _re

                def _rag_progress(msg):
                    m = _re.search(r"batch (\d+)/(\d+)", msg)
                    if m:
                        bi, bt = int(m.group(1)), int(m.group(2))
                        v = 15 + int((bi / bt) * 25)
                        set_progress((min(v, 40), f"📄 {msg}"))
                    elif "✅" in msg:
                        set_progress((40, msg))
                    else:
                        set_progress((18, f"📄 {msg}"))

                rag_system = AbstractRAG(llm_client)
                rag_system.index_abstracts(documents, progress_callback=_rag_progress)
                t_rag = time.time()
                logger.info(f"Abstracts indexed in {t_rag - t_load:.2f}s")

                set_progress((42, "🧬 Initializing node index..."))

                # Initialize Node RAG System with Persistent Cache (New in v1.1.0)
                from netmedex.node_rag import GraphNode, NodeRAG

                # Determine persistent directory based on graph path
                # Example: data/graph.pickle -> data/graph.pickle_chroma
                persist_dir = f"{savepath['graph']}_chroma_{scope_signature(selected_scope)}"

                # Close the existing NodeRAG for this graph BEFORE opening a new
                # PersistentClient on the same directory.  If the old handle is still
                # open, SQLite WAL-mode will block the new connection indefinitely.
                _session_id_for_close = savepath["graph"]
                if _session_id_for_close in _sessions:
                    _old_session = _sessions[_session_id_for_close]
                    _old_gr = getattr(
                        getattr(_old_session.get("session"), "graph_retriever", None),
                        "node_rag",
                        None,
                    )
                    if _old_gr is not None:
                        _old_gr.close()
                        logger.info("Closed old NodeRAG before re-opening persistent store.")

                node_rag = NodeRAG(llm_client, persist_directory=persist_dir)

                def _node_progress(msg):
                    if "✅" in msg or "cache" in msg.lower():
                        set_progress((65, msg))
                    else:
                        set_progress((55, f"🧬 {msg}"))

                if not node_rag.is_indexed():
                    total_nodes = len(G.nodes)
                    # Optimization for large graphs: only index selected nodes + nodes in selected edges
                    if total_nodes > 1000:
                        logger.info(
                            f"Large graph detected ({total_nodes} nodes). Indexing selection only for instant initialization."
                        )
                        graph_nodes = []
                        for node_id in core_node_ids:
                            if node_id in G.nodes:
                                data = G.nodes[node_id]
                                name = data.get("name", str(node_id))
                                node_type = data.get("type", "Entity")
                                graph_nodes.append(
                                    GraphNode(
                                        node_id=str(node_id), name=name, type=node_type, metadata=data
                                    )
                                )

                        if graph_nodes:
                            set_progress((48, f"🧬 Indexing {len(graph_nodes)} nodes..."))
                            node_rag.index_nodes(graph_nodes, progress_callback=_node_progress)
                            logger.info(
                                f"Partial indexing complete: {len(graph_nodes)}/ {total_nodes} nodes indexed."
                            )
                        _node_index_count = len(graph_nodes)
                        _node_index_mode = "partial"
                    else:
                        logger.info(
                            f"Small graph detected ({total_nodes} nodes). Building full node list..."
                        )
                        graph_nodes = []
                        for node_id, data in G.nodes(data=True):
                            name = data.get("name", str(node_id))
                            node_type = data.get("type", "Entity")
                            graph_node = GraphNode(
                                node_id=str(node_id), name=name, type=node_type, metadata=data
                            )
                            graph_nodes.append(graph_node)

                        set_progress((48, f"🧬 Indexing {len(graph_nodes)} nodes..."))
                        node_rag.index_nodes(graph_nodes, progress_callback=_node_progress)
                        logger.info(f"Full indexing complete: {len(graph_nodes)} nodes indexed.")
                        _node_index_count = len(graph_nodes)
                        _node_index_mode = "full"
                else:
                    logger.info("NodeRAG already indexed. Skipping re-scan.")
                    _node_index_count = (
                        node_rag.count() if hasattr(node_rag, "count") else len(G.nodes)
                    )
                    _node_index_mode = "cached"

                t_node = time.time()
                logger.info(f"Node indexing check in {t_node - t_rag:.2f}s")

                set_progress((68, "🌐 Building graph retriever..."))

                # Initialize Graph Retriever with NodeRAG
                from netmedex.graph_rag import GraphRetriever

                graph_retriever = GraphRetriever(G, node_rag=node_rag)
                logger.info("GraphRetriever initialized with full graph")

                # Initialize chat session with Hybrid RAG
                session = ChatSession(
                    rag_system,
                    chat_llm_client,
                    graph_retriever=graph_retriever,
                    topic=search_query if search_query else "biomedical research",
                )
            else:
                session, rag_system = project
                t_rag = t_node = time.time()
                _node_index_count = G.number_of_nodes()
                _node_index_mode = "project backend"

            set_progress((74, "✨ Generating AI summary..."))

            # Register the new session (old NodeRAG was already closed before NodeRAG init above)
            session_id = savepath["graph"]
            if history_path.exists():
                session.load_from_file(str(history_path))
            _sessions[session_id] = {
                "session": session,
                "rag": rag_system,
                "query_language": effective_language,
                "initial_language": effective_language,
            }
            if hasattr(session, "session_language"):
                session.session_language = effective_language

            context_banner = [
                html.Div(
                    [
                        html.Span("🔍 Search Query: ", className="fw-bold"),
                        html.Span(search_query if search_query else "(No query text)"),
                    ],
                    className="chat-context-query",
                )
            ]

            from webapp.components.chat import create_message_component

            prompt_lang = effective_language

            # The [INTERNAL_BOOTSTRAP] sentinel tells send_message() to:
            #   1. Use self.topic (= the real search query) for RAG retrieval, not this prompt text
            #   2. Skip translation passes
            # The 5-layer structure is governed entirely by the system_prompt in ChatSession,
            # so we must NOT duplicate format instructions here (they would conflict).
            topic_display = search_query if search_query else "the selected abstracts"
            bootstrap_prompt = (
                f"[INTERNAL_BOOTSTRAP] Provide a comprehensive integrated analysis of {topic_display} "
                f"based on the selected PubMed abstracts and knowledge graph. "
                f"Respond in {prompt_lang}."
            )

            logger.info(
                f"Generating initial summary (topic='{topic_display}', output: {prompt_lang})..."
            )
            summary_result = session.send_message(
                bootstrap_prompt,
                session_language=effective_language,
                skip_translation=True,  # The translation instruction is embedded in the prompt
                focus_nodes=list(core_node_ids) if core_node_ids else None,
            )
            t_sum = time.time()
            logger.info(f"Initial summary generated in {t_sum - t_node:.2f}s")
            logger.info(f"Total Analyze Selection time: {t_sum - t0:.2f}s")
            set_progress((95, "🎉 Almost done..."))
            bootstrap_user = summary_result.get("user_msg")
            if bootstrap_user is not None:
                if bootstrap_user in session.history:
                    session.history.remove(bootstrap_user)
                if bootstrap_user in session.full_history:
                    session.full_history.remove(bootstrap_user)

            # Extract 2-hop paths from the initial summary for Graph highlighting
            twohop_paths = summary_result.get("twohop_paths", [])
            if G is not None:
                twohop_paths = _extract_topology_paths_from_response(
                    G,
                    summary_result,
                    search_query=search_query,
                )
            # Store in session for subsequent messages
            _sessions[session_id]["twohop_paths"] = twohop_paths
            # Cache focus_nodes so follow-up messages reuse the same node set
            # instead of re-running find_relevant_nodes() on every turn (O(n²) risk)
            _sessions[session_id]["focus_nodes"] = list(core_node_ids) if core_node_ids else None

            if summary_result.get("success"):
                summary_msg = summary_result.get("assistant_msg")
                if summary_msg:
                    summary_msg.paths = twohop_paths
                    summary_msg.view_snapshot = pending_view_snapshot
                summary_content = summary_result.get("message") or (
                    summary_msg.content if summary_msg else ""
                )
                suggestions, clean_content = parse_suggestions(summary_content, language=effective_language)
                cited_in_summary = _grounded_cited_pmids(
                    summary_content,
                    sources=summary_result.get("sources") or (summary_msg.sources if summary_msg else None),
                    pmids_used=summary_result.get("pmids_used"),
                )
                context = _turn_context("focused", False, selected_scope, None, G, cited_in_summary)
                if summary_msg:
                    summary_msg.turn_context = context
                summary_component = create_message_component(
                    "assistant",
                    clean_content,
                    cited_in_summary or (summary_msg.sources if summary_msg else None),
                    turn_context=context,
                    msg_id=summary_msg.msg_id if summary_msg else None,
                    suggestions=suggestions,
                    paths=twohop_paths,
                    language=effective_language,
                    pmid_titles=_pmid_titles(session),
                )
                messages = [summary_component]
            else:
                fallback_summary = chat_label("summary_error", effective_language)
                suggestions = default_questions(effective_language)
                messages = [
                    create_message_component(
                        "assistant",
                        fallback_summary,
                        msg_id="bootstrap-msg",
                        suggestions=suggestions,
                        language=effective_language,
                    )
                ]

            _index_summary = (
                f"📊 {matched_abstract_count} abstracts · "
                f"{_node_index_count} nodes ({_node_index_mode})"
            )
            logger.info("Indexing summary: %s", _index_summary)

            messages = _strip_message_suggestions(render_messages(records(session_id))) + messages
            with history_transaction(session_id):
                require_scope(session_id, initial_scope)
                session.save_to_file(str(history_path))
                write_chat_scope(session_id, selected_scope["pmids"])
                _mark_session_scope(session_id)
            reset_btn = [html.I(className="bi bi-arrow-counterclockwise me-2"), "Reset to Full Network"]
            return (
                True,
                _index_summary,
                False,  # Enable input
                False,  # Enable send button
                {"display": "block"},  # Show clear button
                context_banner,
                {"display": "block"},
                messages,
                reset_btn,
                None,  # ⚠️ FIX: Clear suggested-question-store on re-initialization
                no_update,
                twohop_paths,
                "subnetwork",
            )

        except dash.exceptions.PreventUpdate:
            raise
        except Exception as e:
            logger.error(f"Error initializing chat: {e}")
            return (
                False,
                f"❌ Error: {str(e)}",
                True,
                True,
                {"display": "none"},
                no_update,
                {"display": "none"},
                no_update,
                reset_btn,
                no_update,
                no_update,
                [],
                scope_state,
            )

        finally:
            if analysis_lock:
                analysis_lock.release()

    # Gate every view update by the originating session, including draft changes.
    app.clientside_callback(
        """function(result, token, draft) {
            const skip = window.dash_clientside.no_update;
            if (!result || result.token !== token) return Array(4).fill(skip);
            return [result.messages, result.sent && draft === result.sent ? "" : skip,
                    "", {display:"inline-block"}];
        }""",
        Output("chat-messages", "children", allow_duplicate=True),
        Output("chat-input-box", "value", allow_duplicate=True),
        Output("chat-processing-status", "children", allow_duplicate=True),
        Output("clear-chat-btn", "style", allow_duplicate=True),
        Input("nexia-turn-result", "data"),
        State("current-session-path", "data"),
        State("chat-input-box", "value"),
        prevent_initial_call=True,
    )

    @app.callback(
        [
            Output("nexia-turn-result", "data"),
            Output("nexia-history-refresh", "data"),
        ],
        [
            Input("chat-send-btn", "n_clicks"),
            Input("synthesize-from-view-btn", "n_clicks"),
            Input("suggested-question-store", "data"),
        ],
        [
            State("chat-input-box", "value"),
            State("chat-messages", "children"),
            State("session-language", "data"),
            State("chat-send-btn", "disabled"),
            State("current-session-path", "data"),
            State("data-input", "value"),
            State("llm-provider-selector", "value"),
            State("openai-api-key-input", "value"),
            State("openai-model-selector", "value"),
            State("openai-custom-model-input", "value"),
            State("google-api-key-input", "value"),
            State("google-model-selector", "value"),
            State("google-safety-setting", "value"),
            State("llm-base-url-input", "value"),
            State("llm-model-input", "value"),
            State("openrouter-api-key-input", "value"),
            State("openrouter-model-selector", "value"),
            State("openrouter-custom-model-input", "value"),
            State("nvidia-api-key-input", "value"),
            State("nvidia-nim-base-url-input", "value"),
            State("nvidia-model-selector", "value"),
            State("groq-api-key-input", "value"),
            State("groq-model-selector", "value"),
            State("groq-custom-model-input", "value"),
            State("anthropic-api-key-input", "value"),
            State("anthropic-model-selector", "value"),
            State("anthropic-custom-model-input", "value"),
            State("chat-model-override-toggle", "value"),
            State("chat-override-provider", "value"),
            State("chat-override-api-key", "value"),
            State("chat-override-model", "value"),
            State("chat-override-custom-model", "value"),
            State("chat-override-base-url", "value"),
            State("strict-pmid-grounding-toggle", "value"),
            State("chat-visible-subnetwork", "data"),
            State("chat-use-graph-network", "value"),
            State("chat-enable-auditor", "value"),
            State("relation-verifier-provider", "value"),
            State("relation-verifier-api-key", "value"),
            State("relation-verifier-model", "value"),
            State("relation-verifier-custom-model", "value"),
            State("relation-verifier-base-url", "value"),
            State("pending-view-snapshot", "data"),
            State("discovery-path", "value"),
            State("discovery-preview", "data"),
        ],
        running=[
            (Output("chat-reset-scope-btn", "disabled", allow_duplicate=True), True, False),
            (Output("chat-send-btn", "disabled", allow_duplicate=True), True, False),
            (Output("synthesize-from-view-btn", "disabled"), True, False),
            (
                Output("chat-send-btn", "className"),
                "chat-send-button is-responding",
                "chat-send-button",
            ),
            (
                Output("nexia-thinking-indicator", "className"),
                "nexia-thinking-indicator is-active",
                "nexia-thinking-indicator",
            ),
        ],
        prevent_initial_call=True,
    )
    def send_message(
        n1,
        synthesis_clicks,
        suggested_input,
        main_input,
        current_messages,
        _session_language,
        is_disabled,
        session_data,
        search_query,
        llm_provider,
        openai_api_key,
        openai_model,
        openai_custom_model,
        google_api_key,
        google_model,
        google_safety_setting,
        llm_base_url,
        llm_model,
        openrouter_api_key,
        openrouter_model,
        openrouter_custom_model,
        nvidia_api_key,
        nvidia_nim_base_url,
        nvidia_model,
        groq_api_key,
        groq_model,
        groq_custom_model,
        anthropic_api_key,
        anthropic_model,
        anthropic_custom_model,
        chat_override_toggle,
        chat_override_provider,
        chat_override_api_key,
        chat_override_model,
        chat_override_custom_model,
        chat_override_base_url,
        strict_pmid_grounding_toggle,
        visible_subnetwork=None,
        main_use_graph_network="focused",
        main_enable_auditor=False,
        relation_verifier_provider=None,
        relation_verifier_api_key=None,
        relation_verifier_model=None,
        relation_verifier_custom_model=None,
        relation_verifier_base_url=None,
        pending_view_snapshot=None,
        discovery_selection=None,
        discovery_preview=None,
    ):
        """
        Process user message and get AI response.
        """
        global _sessions
        turn_token = session_data

        def turn_result(messages, sent=None):
            return {"token": turn_token, "messages":messages, "sent":sent}, len(messages)


        ctx = dash.callback_context
        if not ctx.triggered:
            raise dash.exceptions.PreventUpdate

        trigger_id = ctx.triggered[0]["prop_id"].split(".")[0]

        # Prevent double trigger if buttons are already disabled
        if is_disabled and trigger_id == "chat-send-btn":
            raise dash.exceptions.PreventUpdate

        # Determine user input source
        forced_language = None
        synthesis = trigger_id == "synthesize-from-view-btn"
        if synthesis:
            if not synthesis_clicks:
                raise dash.exceptions.PreventUpdate
            user_input, forced_language = _view_synthesis_request(search_query, session_data, _session_language)
        elif trigger_id == "suggested-question-store":
            if isinstance(suggested_input, dict):
                if suggested_input.get("token") != turn_token:
                    raise dash.exceptions.PreventUpdate
                user_input = suggested_input["question"]
                forced_language = str(suggested_input.get("language") or "").strip() or None
            else:
                user_input = suggested_input
        else:
            user_input = main_input

        if isinstance(user_input, list):
            user_input = " ".join(str(x) for x in user_input if x is not None)
        user_input = str(user_input).strip() if user_input is not None else ""

        if not user_input:
            raise dash.exceptions.PreventUpdate

        # Guard: session may be missing if server was restarted after graph was built
        try:
            savepath = _resolve_savepath(session_data)
        except SessionPathError:
            savepath = None

        def needs_rebuild():
            if not savepath:
                return False
            cached = _sessions.get(savepath["graph"])
            try:
                signature = scope_signature(read_chat_scope(savepath["graph"]))
            except (ValueError, OSError):
                return True
            return cached is None or cached.get("scope_signature") != signature

        rebuild_failed = False
        if needs_rebuild():
            with _session_rebuild_lock:
                # Re-check inside the lock: another thread may have already
                # rebuilt this exact session while we were waiting -- reuse its
                # result instead of racing a second, concurrent rebuild.
                if needs_rebuild():
                    try:

                        if os.path.exists(savepath["graph"]):
                            llm_client = _initialize_llm_from_callback_state(
                                llm_provider=llm_provider,
                                openai_api_key=openai_api_key,
                                openai_model=openai_model,
                                openai_custom_model=openai_custom_model,
                                google_api_key=google_api_key,
                                google_model=google_model,
                                google_safety_setting=google_safety_setting,
                                llm_base_url=llm_base_url,
                                llm_model=llm_model,
                                openrouter_api_key=openrouter_api_key,
                                openrouter_model=openrouter_model,
                                openrouter_custom_model=openrouter_custom_model,
                                nvidia_api_key=nvidia_api_key,
                                nvidia_nim_base_url=nvidia_nim_base_url,
                                nvidia_model=nvidia_model,
                                groq_api_key=groq_api_key,
                                groq_model=groq_model,
                                groq_custom_model=groq_custom_model,
                                anthropic_api_key=anthropic_api_key,
                                anthropic_model=anthropic_model,
                                anthropic_custom_model=anthropic_custom_model,
                            )
                            if not llm_client.client and not llm_client.anthropic_client:
                                logger.warning(
                                    "Rebuilding chat session from graph, but LLM client is not fully initialized. "
                                    "Provider: %s",
                                    llm_client.provider,
                                )
                            chat_llm_client = _resolve_chat_llm_client(
                                llm_client,
                                override_enabled=chat_override_toggle,
                                main_provider=llm_provider,
                                override_provider=chat_override_provider,
                                override_api_key=chat_override_api_key,
                                override_model=chat_override_model,
                                override_custom_model=chat_override_custom_model,
                                override_base_url=chat_override_base_url,
                            )
                            _rebuild_chat_session_from_graph(
                                savepath,
                                chat_llm_client,
                                topic=search_query,
                            )
                        else:
                            raise ValueError("Graph session is no longer available")
                    except Exception as e:
                        rebuild_failed = True
                        logger.error(f"Failed to rebuild chat session from graph: {e}")

        if rebuild_failed or not savepath or savepath["graph"] not in _sessions:
            from webapp.components.chat import create_message_component

            err_msg = create_message_component(
                "assistant",
                "⚠️ " + chat_label("context_error", forced_language or infer_display_language(user_input)),
                suggestions=[],  # no follow-up question buttons on an error
            )
            msgs = list(current_messages or []) + [err_msg]
            return turn_result(msgs)

        turn_view, active_view_snapshot = _turn_view(
            main_use_graph_network, synthesis, visible_subnetwork, pending_view_snapshot
        )

        session_data = _sessions[savepath["graph"]]
        session = session_data["session"]

        if main_use_graph_network == "discovery":
            from webapp.callbacks.discovery import discovery_view
            turn_view = discovery_view(discovery_selection)
            active_view_snapshot = None
            preview = discovery_preview or {}
            if (not turn_view or preview.get("selection") != discovery_selection
                    or preview.get("session") != turn_token):
                return turn_result(list(current_messages or []) + [
                    html.Div("Wait for a Discovery path to load before asking NEXIA.", className="alert alert-info")
                ])
            retriever = getattr(session, "graph_retriever", None)
            if not retriever or not all(retriever.graph.has_edge(a, b) for a, b in turn_view["active_edge_pairs"]):
                return turn_result(list(current_messages or []) + [
                    html.Div("The applied literature scope does not include this entire path. "
                             "Choose another path or change Scope.", className="alert alert-info")
                ])

        turn_lock = session_data.setdefault("turn_lock", threading.Lock())
        if not turn_lock.acquire(blocking=False):
            raise dash.exceptions.PreventUpdate

        worker_lock = ChatTurnLock(savepath["graph"])
        try:
            acquired = worker_lock.acquire()
        except Exception:
            turn_lock.release()
            raise
        if not acquired:
            turn_lock.release()
            raise dash.exceptions.PreventUpdate

        try:
            from webapp.components.chat import create_message_component

            pre_send_sig = session_data.get("scope_signature")
            require_scope(savepath["graph"], pre_send_sig)
            # Other Gunicorn workers may have completed the preceding turn.
            from pathlib import Path
            history_file = Path(savepath["graph"]).parent / "chat_history.json"
            if history_file.exists():
                session.load_from_file(str(history_file))

            current_messages = render_messages(records(savepath["graph"]), _pmid_titles(session))
            previous_language = (
                getattr(session, "session_language", None)
                or session_data.get("query_language") or _session_language or "English"
            )
            effective_language = (
                forced_language
                if forced_language
                else resolve_reply_language(
                    user_input, previous_language, getattr(session, "llm", None)
                )
            )

            # Persist language state
            session_data["query_language"] = effective_language
            if hasattr(session, "session_language"):
                session.session_language = effective_language

            # Pass focus_nodes=None so find_relevant_nodes() runs fresh on each
            # user question — reusing the initial selection caused every follow-up
            # to receive identical graph context, producing repetitive responses.
            enable_auditor = bool(main_enable_auditor)
            auditor_llm_client = None
            if enable_auditor:
                try:
                    from webapp.llm import LLMClient

                    base_client = getattr(session, "llm", None)
                    v_provider = (relation_verifier_provider or "").strip().lower()
                    main_prov = (getattr(base_client, "provider", None) or llm_provider or "openai").strip().lower()
                    v_model = (
                        relation_verifier_custom_model
                        if relation_verifier_model == "custom"
                        else relation_verifier_model
                    )
                    if not v_provider or v_provider == main_prov:
                        if v_model and base_client and v_model != getattr(base_client, "model", None):
                            cand = LLMClient()
                            cand.initialize_client(
                                provider=main_prov,
                                api_key=getattr(base_client, "api_key", None),
                                base_url=getattr(base_client, "base_url", None),
                                model=v_model,
                            )
                            if cand.is_available():
                                auditor_llm_client = cand
                        if auditor_llm_client is None:
                            auditor_llm_client = base_client
                    else:
                        cand = LLMClient()
                        cand.initialize_client(
                            provider=v_provider,
                            api_key=(relation_verifier_api_key or "").strip() or None,
                            base_url=(relation_verifier_base_url or "").strip() or None,
                            model=v_model or None,
                        )
                        auditor_llm_client = cand if cand.is_available() else base_client
                except Exception as _ae:
                    logger.warning(f"Auditor LLM setup fallback to main chat LLM: {_ae}")
                    auditor_llm_client = getattr(session, "llm", None)

            require_scope(savepath["graph"], pre_send_sig)
            response = session.send_message(
                user_input,
                session_language=effective_language,
                focus_nodes=None,
                strict_pmid_grounding="enabled" in (strict_pmid_grounding_toggle or []),
                view_nodes=turn_view,
                auditor_llm=auditor_llm_client,
                enable_audit=enable_auditor,
                view_snapshot=active_view_snapshot,
            )

            require_scope(savepath["graph"], pre_send_sig)

            if response["success"]:
                # Use returned message objects for stability instead of relying on history indexing
                user_msg_obj = response.get("user_msg")
                assistant_msg_obj = response.get("assistant_msg")

                # Fallback if objects are missing
                if not user_msg_obj:
                    user_msg_obj = session.history[-2]
                if not assistant_msg_obj:
                    assistant_msg_obj = session.history[-1]

                response_content = response.get("message") or (
                    assistant_msg_obj.content if assistant_msg_obj else ""
                )
                suggestions, clean_content = parse_suggestions(response_content, language=effective_language)

                # Sources = only show retrieved/verified PMIDs cited/mentioned in the text
                cited_in_response = _grounded_cited_pmids(
                    response_content,
                    sources=response.get("sources"),
                    pmids_used=response.get("pmids_used"),
                )

                # Update 2-hop / topology paths from the latest response
                twohop_paths = response.get("twohop_paths", [])
                graph_obj = None
                if hasattr(session, "graph_retriever") and session.graph_retriever:
                    graph_obj = getattr(session.graph_retriever, "graph", None)
                if graph_obj is None and savepath and os.path.exists(savepath.get("graph", "")):
                    try:
                        from netmedex.graph import load_graph
                        graph_obj = load_graph(savepath["graph"])
                    except Exception:
                        pass
                if graph_obj is not None:
                    twohop_paths = _extract_topology_paths_from_response(
                        graph_obj,
                        response,
                        cited_in_response,
                        search_query=user_input,
                    )

                if twohop_paths and savepath:
                    _sessions[savepath["graph"]]["twohop_paths"] = twohop_paths

                # Proactive nudge: this turn had no directional edges to reason over
                # and the network wasn't already built with Semantic Analysis, so
                # Layer 3 (Causal Biomedical Mechanism) had nothing to work with.
                # Surfaced here -- inline with the answer -- instead of relying on
                # the user to notice Layer 3's own in-text skip message. Skipped for
                # Compact Mode answers (any language's "[Direct Answer]" label) --
                # those deliberately skip Layer 3 regardless of edge method, so the
                # nudge would be a false alarm there.
                is_compact_mode_answer = any(
                    label in clean_content
                    for label in ("[Direct Answer]", "[直接回答]", "[직접 답변]")
                )
                if response.get("suggest_semantic_edge_method") and not is_compact_mode_answer:
                    notice = chat_label("semantic", effective_language)
                    if notice:
                        clean_content += f"\n\n---\n💡 {notice}"


                # Retrieval quietly ran on the untranslated query (query translation
                # was needed but the LLM call was unavailable or failed -- see
                # chat.py's English Intermediary). Without this, the answer looks
                # identical to a normal retrieval that just happened to score lower;
                # measured impact is nDCG@10 dropping by roughly half. Not folded
                # into the same "not is_compact_mode_answer" guard above: this is a
                # retrieval-quality warning independent of which answer layers ran.
                if response.get("translation_degraded"):
                    notice = chat_label("translation", effective_language)
                    if notice:
                        clean_content += f"\n\n---\n⚠️ {notice}"


                context = _turn_context(
                    main_use_graph_network, synthesis, read_chat_scope(savepath["graph"]),
                    turn_view, graph_obj, cited_in_response or assistant_msg_obj.sources,
                )
                assistant_msg_obj.turn_context = context
                user_msg_obj.turn_context = context
                ai_msg = create_message_component(
                    "assistant",
                    clean_content,
                    cited_in_response or assistant_msg_obj.sources,
                    research_question=user_input,
                    msg_id=assistant_msg_obj.msg_id,
                    suggestions=suggestions,
                    paths=twohop_paths,
                    language=effective_language,
                    pmid_titles=_pmid_titles(session),
                    view_scoped=bool(getattr(assistant_msg_obj, "view_scoped", False)),
                    turn_context=context,
                )
            else:
                # Handle error case
                assistant_msg_obj = session.history[-1] if session.history else None
                user_msg_obj = None
                ai_msg = create_message_component(
                    "assistant",
                    "❌ " + chat_label("error", effective_language),
                    suggestions=[],  # no follow-up question buttons on an error
                    language=effective_language,
                    msg_id=assistant_msg_obj.msg_id if assistant_msg_obj else None,
                )
                twohop_paths = []

            if assistant_msg_obj and response.get("success"):
                assistant_msg_obj.paths = twohop_paths
            # Strip suggestions from all previous messages — only the newest reply
            # should show pill questions, avoiding repeated rows of the same pills.
            previous = _strip_message_suggestions(
                list(current_messages) if current_messages else []
            )
            turn = create_message_component(
                "user", user_msg_obj.content if user_msg_obj else user_input,
                msg_id=getattr(user_msg_obj, "msg_id", None), language=effective_language,
                view_snapshot=getattr(user_msg_obj, "view_snapshot", None) or active_view_snapshot,
                reply=ai_msg,
            )
            messages = previous + [turn]

            with history_transaction(savepath["graph"]):
                require_scope(savepath["graph"], pre_send_sig)
                session.save_to_file(str(history_file))

            logger.info(f"send_message SUCCESS for trigger: {trigger_id}")
            # Do not auto-overwrite the user's canvas highlight when Chat replies:
            # the reply still embeds clickable path lines and entity pills so the
            # user can highlight any specific entity or path on demand.
            return turn_result(messages, main_input if trigger_id == "chat-send-btn" else None)

        except dash.exceptions.PreventUpdate:
            raise
        except Exception as e:
            logger.error(f"Error sending message: {e}")
            from webapp.components.chat import create_message_component

            error_language = locals().get("effective_language") or forced_language or infer_display_language(user_input)
            error_msg = create_message_component(
                "assistant", "❌ " + chat_label("error", error_language),
                suggestions=[], language=error_language)
            messages = list(current_messages) if current_messages else []
            messages.append(error_msg)
            return turn_result(messages)
        finally:
            worker_lock.release()
            turn_lock.release()


    @app.callback(
        [
            Output("chat-messages", "children", allow_duplicate=True),
            Output("chat-session-active", "data", allow_duplicate=True),
            Output("chat-status", "children", allow_duplicate=True),
            Output("chat-input-box", "disabled", allow_duplicate=True),
            Output("chat-send-btn", "disabled", allow_duplicate=True),
            Output("clear-chat-btn", "style", allow_duplicate=True),
            Output("chat-context-banner", "children", allow_duplicate=True),
            Output("chat-context-banner", "style", allow_duplicate=True),
            Output("twohop-highlight-paths", "data", allow_duplicate=True),
            Output("chat-scope-state", "data", allow_duplicate=True),
            Output("chat-input-box", "value", allow_duplicate=True),
            Output("chat-processing-status", "children", allow_duplicate=True),
        ],
        [
            Input("clear-chat-btn", "n_clicks"),
        ],
        State("current-session-path", "data"),
        prevent_initial_call=True,
    )
    def clear_chat(n_clicks, session_data):
        if not n_clicks:
            raise dash.exceptions.PreventUpdate

        # Clear session
        try:
            savepath = _resolve_savepath(session_data)
        except SessionPathError:
            savepath = None

        if savepath and savepath["graph"] in _sessions:
            cached_session = _sessions.pop(savepath["graph"], None) or {}
            try:
                gr = getattr(
                    getattr(cached_session.get("session"), "graph_retriever", None),
                    "node_rag",
                    None,
                )
                if gr is not None:
                    gr.close()
                if cached_session.get("session") is not None:
                    cached_session["session"].clear()
                if cached_session.get("rag") is not None:
                    cached_session["rag"].clear()
            except Exception as _ce:
                logger.warning("clear_chat in-memory cleanup warning: %s", _ce)

        # Delete chat history file from disk and bump chat_scope revision so
        # other workers or in-flight LLM turns cannot restore stale history.
        if savepath:
            path = savepath["graph"]
            with history_transaction(path):
                write_chat_scope(path, reset_history=True)
                Path(path).with_name("chat_history.json").unlink(missing_ok=True)
                Path(path).with_name(ARCHIVE).unlink(missing_ok=True)
                from webapp.research_report import DISCOVERY
                Path(path).with_name(DISCOVERY).unlink(missing_ok=True)
                _sessions.pop(path, None)

        messages = [
            html.Div(
                [
                    html.Div(
                        "Welcome to NEXIA", className="text-primary fw-bold text-center mb-2"
                    ),
                    html.Div(
                        "Ask a question directly, or select nodes and edges to focus on a sub-network.",
                        className="text-muted text-center small",
                    ),
                ],
                id="chat-welcome-message",
            )
        ]

        return (
            messages,
            False,  # Session not active
            "",  # Clear status
            False,  # Allow direct questions after rebuilding context
            False,  # Allow direct questions after rebuilding context
            {"display": "none"},  # Hide clear button
            None,
            {"display": "none"},
            [],  # Clear sub-network highlight paths
            "full",  # Reset the scope indicator
            "",
            "",  # chat-processing-status
        )

    @app.callback(
        Output("download-chat-history", "data"),
        Input("download-chat-btn", "n_clicks"),
        Input({"type":"history-report","index":ALL}, "n_clicks"),
        State("current-session-path", "data"),
        State("search-history-store", "data"),
        prevent_initial_call=True,
    )
    def download_chat_history(clicks, history_clicks, token, history):
        from webapp.callbacks.search_history import _entries

        trigger = dash.ctx.triggered_id
        if isinstance(trigger, dict):
            i = trigger["index"]
            entries = _entries(history)
            if not 0 <= i < min(len(history_clicks), len(entries)) or not history_clicks[i]:
                raise dash.exceptions.PreventUpdate
            token = entries[i]["token"]
        elif not clicks:
            raise dash.exceptions.PreventUpdate
        if not token:
            raise dash.exceptions.PreventUpdate
        path = _resolve_savepath(token)["graph"]
        return dcc.send_string(report_html(path, load_graph_cached(path)), "NetMedEx-NEXIA.html")

    app.clientside_callback(
        """function() { return {display: "flex"}; }""",
        Output("chat-modal", "style"),
        Input("expand-chat-btn", "n_clicks"),
        Input("synthesize-from-view-btn", "n_clicks"),
        prevent_initial_call=True,
    )

    # Callback to handle suggested question clicks by populating the input box (Backported from Pediatric Portal)
    @app.callback(
        [
            Output("chat-input-box", "value", allow_duplicate=True),
            Output("suggested-question-store", "data", allow_duplicate=True),
            Output("sidebar-panel-toggle", "active_tab", allow_duplicate=True),
        ],
        [Input({"type": "suggested-question", "index": ALL}, "n_clicks")],
        [
            State({"type": "suggested-question", "index": ALL}, "children"),
            State("sidebar-panel-toggle", "active_tab"),
        ],
        prevent_initial_call=True,
    )
    def handle_suggested_question(n_clicks_list, question_texts, current_tab):
        ctx = dash.callback_context
        if not ctx.triggered or not any(n_clicks_list):
            raise dash.exceptions.PreventUpdate

        trigger_info = ctx.triggered[0]

        # Guard: when new pills are added to the DOM after an AI response, Dash
        # re-fires this ALL-pattern callback with value=None/0 for the new pill
        # while old pills still have n_clicks>0, causing any() to pass falsely.
        # Only proceed if the triggering component actually received a real click.
        if not trigger_info.get("value"):
            raise dash.exceptions.PreventUpdate

        import json

        try:
            prop_id = trigger_info["prop_id"]
            # Format is {"index":"...","type":"suggested-question"}.n_clicks
            json_str = prop_id.split(".n_clicks")[0]
            triggered_index = json.loads(json_str)["index"]

            # Find the match in question_texts
            inputs = ctx.inputs_list[0]
            for i, input_item in enumerate(inputs):
                if input_item["id"]["index"] == triggered_index:
                    raw_text = question_texts[i]
                    if isinstance(raw_text, list):
                        raw_text = " ".join(str(item) for item in raw_text if item is not None)
                    matched_text = str(raw_text).strip() if raw_text is not None else ""
                    return no_update, matched_text, no_update
        except Exception as e:
            logger.error(f"Error identifying clicked question: {e}")

        raise dash.exceptions.PreventUpdate

    app.clientside_callback(
        """
        function(children) {
            if (!children) return window.dash_clientside.no_update;
            setTimeout(function() {
                var chatContainer = document.getElementById('chat-messages');
                if (!chatContainer) return;
                // Scroll only the transcript, never the surrounding graph or page.
                const latest = chatContainer.lastElementChild;
                if (latest?.querySelector(".turn-discovery")) {
                    const panel = document.getElementById("discovery-panel");
                    if (panel?.classList.contains("is-open")) {
                        document.getElementById("discovery-details").open = false;
                        panel.classList.add("is-reading");
                    }
                }
                const index = document.getElementById("nexia-question-index");
                if (index) {
                    index.options.length = 1;
                    chatContainer.querySelectorAll(".nexia-turn > summary").forEach((heading, i) => {
                        const title = heading.textContent.trim().slice(0, 100);
                        index.add(new Option("Q" + (i + 1) + "  " + title, i + 1));
                    });
                    index.disabled = index.options.length === 1;
                }
                if (latest) {
                    const offset = latest.getBoundingClientRect().top - chatContainer.getBoundingClientRect().top;
                    chatContainer.scrollTop += offset - 8;
                }
                const status = document.getElementById('chat-processing-status');
                if (status) status.textContent = '';
                document.getElementById('chat-send-btn')?.classList.remove('processing');

                // Clean up any lingering micro-spinners in suggested questions
                document.querySelectorAll('.suggested-question-btn').forEach(function(btn) {
                    btn.classList.remove('processing');
                    var spinner = btn.querySelector('.spinner-border');
                    if (spinner) spinner.remove();
                    delete btn.dataset.clicked;
                    btn.style.pointerEvents = '';
                    btn.style.opacity = '';
                });
            }, 150);
            return window.dash_clientside.no_update;
        }
        """,
        Output("chat-messages", "style"),  # dummy output
        Input("chat-messages", "children"),
        prevent_initial_call=True,
    )

    # Path focus is cleared explicitly by the user (Clear button, toggling off
    # the active path pill, typing a new search, or Reset Graph View). Do NOT
    # auto-clear twohop-highlight-paths on canvas taps (tapNodeData/tapEdgeData),
    # because dimmed background nodes/edges sit under visually blank areas and
    # tapping to inspect evidence or pan would abruptly reset the pathway view.

    # Path controls update twohop-highlight-paths client-side, including modal
    # copies and toggle-off. Do not add a competing server-side writer here.
