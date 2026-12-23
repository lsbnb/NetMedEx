"""Read-only hypothesis review. No model calls or changes to the evidence graph."""
from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from itertools import pairwise
from urllib.parse import urlencode

import requests
from lxml import etree

from netmedex.discovery_rank import automatic_paths, signals
from netmedex.path_corpus import session_pmids
from netmedex.path_discovery import article_id
from netmedex.path_evidence import TIERS, PathEvidence
from netmedex.question_focus import question_texts
from netmedex.relation_types import relation_polarity


def semantic_coverage(graph):
    """Count corpus records with a retained semantic relation, independently of API success."""
    corpus = {article_id(pid) for pid in graph.graph.get("pmid_title") or {}}
    if not corpus:
        return None
    linked = set()
    found = False
    for _, _, edge in graph.edges(data=True):
        if edge.get("type") == "semantic":
            found = True
            linked.update(article_id(pid) for pid in edge.get("relations") or ())
    if not found and not graph.graph.get("semantic_stats"):
        return None
    return len(corpus & linked), len(corpus)


def candidates(graph, highlights, elements):
    """Prefer explicitly highlighted chains. Never replace stale selections with guesses."""
    ids = {str(n): n for n in graph}
    raw = {str(d["id"]): d["raw_node_id"] for e in elements or []
           if (d := e.get("data", {})) and "raw_node_id" in d and "id" in d}
    if highlights:
        chains = [
            item.get("raw") or [raw.get(str(k)) for k in item.get("path", [])]
            for item in highlights if isinstance(item, dict)
        ]
    else:
        return automatic_paths(graph)
    paths = []
    for chain in chains:
        path = tuple(ids.get(str(n)) for n in chain)
        if (2 <= len(path) <= 16 and None not in path and len(set(path)) == len(path)
                and all(graph.has_edge(a, b) for a, b in pairwise(path)) and path not in paths):
            paths.append(path)
    return sorted(paths, key=PathEvidence(graph).key)[:10]


def labels(graph, path):
    return [str(graph.nodes[n].get("name") or n) for n in path]


def _term(name):
    # User-provided graph labels cannot introduce operators or PubMed field tags.
    value = re.sub(r'[^\w\s.+/-]', ' ', name)
    return '"' + ' '.join(value.split()) + '"[Title/Abstract]'


def _quote_match(graph, pid, text):
    """Only a continuous, whitespace-normalized title or abstract match is exact."""
    sources = [(graph.graph.get(field) or {}).get(pid)
               for field in ("pmid_title", "pmid_abstract")]
    needle = " ".join(text.split())
    if needle and any(needle in " ".join(s.split()) for s in sources if isinstance(s, str)):
        return True
    return False if sources[1] else None


_TIER_LABELS = {
    "Traditional Chinese": {
        "Exploratory association": "探索性關聯",
        "Potential mechanism": "潛在機制",
        "Evidence-supported steps": "具證據支持的步驟",
    },
    "Japanese": {
        "Exploratory association": "探索的な関連",
        "Potential mechanism": "候補メカニズム",
        "Evidence-supported steps": "エビデンスで支持された段階",
    },
}


def review(graph, path, *, chinese=False, language=None):
    lang = language or ("Traditional Chinese" if chinese else "English")

    def tr(en, zh, ja=None):
        if lang == "Japanese" and ja is not None:
            return ja
        if lang == "Traditional Chinese":
            return zh
        return en

    info = PathEvidence(graph).describe(path)
    names = labels(graph, path)
    steps = []
    for (a, b), step in zip(pairwise(names), info["steps"], strict=True):
        flags = []
        if not step["forward"]:
            flags.append(tr(
                "No aligned forward quote",
                "缺少方向一致的引句",
                "順方向の引用文なし",
            ))
        if step["reverse"]:
            flags.append(tr(
                "Reverse direction reported",
                "有反向關係報告",
                "逆方向の報告あり",
            ))
        if step["mixed"]:
            flags.append(tr(
                "Opposing signs",
                "存在相反極性",
                "相反する極性",
            ))
        if step["null"]:
            flags.append(tr(
                "No-effect annotation",
                "有無效果註記",
                "効果なしの注記",
            ))
        quotes = [
            {"direction": "Forward" if forward else "Reverse", "relation": rel,
             "pmid": pid, "text": text, "exact": _quote_match(graph, pid, text)}
            for (forward, rel, pid), text in sorted(step["quotes"].items())
        ]
        if any(q["exact"] is False for q in quotes):
            flags.append(tr(
                "No continuous match in stored title or abstract",
                "保存的標題或摘要中無連續完全匹配",
                "保存されたタイトル・抄録に連続一致なし",
            ))
        if any(q["exact"] is None for q in quotes):
            flags.append(tr(
                "Source text incomplete",
                "來源文本不完整",
                "原文テキスト不完全",
            ))
        steps.append(dict(pair=f"{a} → {b}", papers=sorted(step["papers"]),
                          aligned=sorted(step["aligned"]), flags=flags, quotes=quotes,
                          null=sorted(step["null"])))
    weakest = min(range(len(steps)), key=lambda i: (
        bool(steps[i]["aligned"]), -len(steps[i]["flags"]),
        len(steps[i]["aligned"]), len(steps[i]["papers"])
    ))
    all_terms = [_term(n) for n in names]
    signs = {relation_polarity(r) for r, _ in info["steps"][weakest]["forward"]}
    opposing = []
    if "+" in signs:
        opposing.append("inhibit*[Title/Abstract]")
    if "-" in signs:
        opposing.append("activat*[Title/Abstract]")
    cues = ['"no effect"[Title/Abstract]', '"not associated"[Title/Abstract]',
               '"no significant"[Title/Abstract]', '"did not"[Title/Abstract]', *opposing]
    queries = {
        "Novelty check": " AND ".join(dict.fromkeys(all_terms)),
        "Counter-evidence search": " AND ".join(all_terms[weakest:weakest + 2])
        + " AND (" + " OR ".join(cues) + ")",
    }
    middle = " → ".join(names[1:-1])
    metrics = signals(graph, path, info)
    a, c = names[0], names[-1]
    hypothesis = (
        tr(
            f"Does {middle} mediate the relationship between {a} and {c}?",
            f"「{middle}」是否介導「{a}」與「{c}」之間的關聯？",
            f"「{middle}」は「{a}」と「{c}」の関係を媒介しますか？",
        )
        if middle
        else tr(
            f"Does {a} affect {c}?",
            f"「{a}」是否影響「{c}」？",
            f"「{a}」は「{c}」に影響しますか？",
        )
    )

    warnings = []
    if metrics["mismatch"]:
        warnings.append(metrics["mismatch"])
    if metrics["review_only"]:
        warnings.append(tr("Review articles only", "僅綜述文獻", "総説論文のみ"))
    if metrics["caution"]:
        warnings.append(tr(
            "Check reverse, mixed or null evidence",
            "有反向、相反或無效果的註記",
            "逆方向・相反・効果なしの記載を確認",
        ))
    if any(not species for species in info["species_by_step"]):
        warnings.append(tr("Species information incomplete", "物種資訊不完整", "生物種の情報が不完全"))
    if metrics["separate"]:
        warnings.append(tr(
            "No paper links every step",
            "沒有同一篇文獻連結所有步驟",
            "すべての段階を結ぶ単一論文なし",
        ))
    if middle:
        prediction = tr(
            f"One prediction to assess is whether the association between {a} and {c} weakens after "
            f"accounting for {middle} in comparable studies. Attenuation alone cannot establish mediation.",
            f"在可比較的研究中納入「{middle}」後，「{a}」與「{c}」的關聯是否減弱？"
            "即使減弱，也無法單憑此點確認中介作用。",
            f"比較可能な研究で「{middle}」を考慮した後、「{a}」と「{c}」の関連が弱まるかを検証できます。"
            "減弱だけでは媒介作用の証明にはなりません。",
        )
    else:
        prediction = tr(
            f"Is the association between {a} and {c} reproducible in independent reports?",
            f"其他獨立研究是否也觀察到「{a}」與「{c}」的關聯？",
            f"独立した他の研究でも「{a}」と「{c}」の関連が再現されるかを確認できます。",
        )
    summary = {
        tr("Evidence", "現有證據", "現有エビデンス"): tr(
            f'{metrics["quoted"]}/{len(steps)} steps with forward quotes · {metrics["linked"]} distinct PMIDs',
            f'{len(steps)} 步中有 {metrics["quoted"]} 步具方向引句，共 {metrics["linked"]} 篇不同文獻',
            f'{len(steps)} 段階中 {metrics["quoted"]} 段階に順方向引用あり · 計 {metrics["linked"]} 件の文献',
        ),
        tr("Review first", "優先核對", "優先確認"): steps[weakest]["pair"] + " · " + tr(
            "Check direction and study context",
            "核對方向與研究情境",
            "方向性と研究文脈を確認",
        ),
        tr("Context", "情境與限制", "文脈と制約"): " · ".join(warnings) or tr(
            "Compare tissue, population and outcome",
            "請核對組織、族群與結果指標",
            "組織・対象集団・評価指標を比較してください",
        ),
        tr("Prediction to check", "待檢驗的預測", "検証すべき予測"): prediction,
    }
    coverage = semantic_coverage(graph)
    if coverage:
        summary[tr("Semantic coverage", "語意關聯涵蓋率", "意味関係の網羅率")] = tr(
            f"{coverage[0]} of {coverage[1]} session papers have retained semantic edges.",
            f"圖譜內 {coverage[1]} 篇文獻中，有 {coverage[0]} 篇保留至少一條語意關聯。",
            f"セッション内 {coverage[1]} 件の文献のうち、{coverage[0]} 件に意味関係のエッジが保持されています。",
        )
    if middle:
        summary[tr("Session graph", "本次圖譜", "今回のグラフ")] = (
            tr("Endpoints already linked", "兩端已有連線", "両端は既に接続済み")
            if metrics["direct"]
            else tr(
                "No endpoint edge here. Novelty unknown",
                "圖內未見兩端直接連線，新穎性未知",
                "グラフ内に両端の直接接続なし（新規性は未確定）",
            )
        )
    if not metrics["quoted"]:
        summary[tr("Evidence gap", "證據缺口", "エビデンスのギャップ")] = tr(
            "No step has a matching directional quote. Treat mediation as an open question.",
            "各步驟都缺少符合方向的引句，尚無法判定中介關係。",
            "順方向の引用文がある段階がないため、媒介関係は未解決の課題として扱ってください。",
        )
    raw_tier = TIERS[info["tier"]]
    tier = _TIER_LABELS.get(lang, {}).get(raw_tier, raw_tier)
    return dict(summary=summary, metrics=metrics, question=next(iter(question_texts(graph.graph)), graph.graph.get("question", "")),
                names=names, tier=tier, hypothesis=hypothesis, steps=steps,
                weakest=weakest, common=sorted(info["common"]), queries=queries, language=lang)


def pubmed_url(query):
    return "https://pubmed.ncbi.nlm.nih.gov/?" + urlencode({"term": query})


def _records(response):
    response.raise_for_status()
    parser = etree.XMLParser(resolve_entities=False, load_dtd=False, no_network=True)
    root = etree.fromstring(response.content, parser)
    records = {}
    for article in root.findall("./PubmedArticle/MedlineCitation"):
        pid = article.findtext("PMID")
        title = article.find("Article/ArticleTitle")
        abstract = article.findall("Article/Abstract/AbstractText")
        records[pid] = ("".join(title.itertext()) if title is not None else "",
                        ["".join(part.itertext()) for part in abstract])
    return records


def _excerpt(term, record):
    """Only show complete single sentences containing every literal label and requested cue."""
    title, parts = record
    required, _, counter = term.partition(" AND (")
    terms = re.findall(r'"([^"]*)"\[Title/Abstract\]', required)
    patterns = [re.compile(r"(?<!\w)" + re.escape(t) + r"(?!\w)", re.I) for t in terms if t.strip()]
    cues = re.findall(r'"([^"]+)"\[Title/Abstract\]|(\w+)\*\[Title/Abstract\]', counter)
    for section in [title, *parts]:
        for sentence in re.split(r"(?<=[.!?])\s+|[\r\n]+", section):
            if not patterns or len(patterns) != len(terms) or not all(p.search(sentence) for p in patterns):
                continue
            if cues and not any(re.search(r"\b" + re.escape(a or b) + (r"\b" if a else ""), sentence, re.I)
                                for a, b in cues):
                continue
            return sentence
    return ""


def screen_pubmed(graph, queries):
    """Bounded bibliographic screen, not a claim verifier. Filter session IDs locally."""
    existing = session_pmids(graph, article_id)
    base = "https://eutils.ncbi.nlm.nih.gov/entrez/eutils/"
    results = {}
    for label, term in queries.items():
        if results:
            time.sleep(.36)
        try:
            response = requests.get(base + "esearch.fcgi", params=dict(
                db="pubmed", term=term, retmode="json", retmax=100, sort="relevance"
            ), timeout=8)
            response.raise_for_status()
            data = response.json()["esearchresult"]
            ids = data["idlist"]
            if (not isinstance(ids, list) or data.get("errorlist") or data.get("error")
                    or not all(isinstance(pid, str) and pid.isdecimal() for pid in ids)):
                raise ValueError
            new = [pid for pid in ids if pid not in existing]
            results[label] = dict(total=int(data["count"]), screened=len(ids), outside=len(new),
                                  pmids=new[:5], warnings=data.get("warninglist") or {})
        except (requests.RequestException, KeyError, ValueError, TypeError):
            results[label] = {"error": "Search unavailable or terms rejected. Check the query in PubMed."}
    pmids = sorted({pid for result in results.values() for pid in result.get("pmids", [])})
    if pmids:
        time.sleep(.36)
        try:
            records = _records(requests.get(base + "efetch.fcgi", params=dict(
                db="pubmed", id=",".join(pmids), retmode="xml"
            ), timeout=8))
        except (requests.RequestException, etree.XMLSyntaxError):
            records = {}
        for label, result in results.items():
            result["articles"] = [
                dict(pmid=pid, title=records[pid][0], excerpt=_excerpt(queries[label], records[pid]))
                for pid in result.get("pmids", []) if pid in records
            ]
    return {"checked": datetime.now(timezone.utc).isoformat(timespec="seconds"), "results": results}


def report_text(reviewed, screen=None):
    """Use the same report for the on-screen review and the downloaded file."""
    lines = ["NetMedEx V2.7 · Discovery report", reviewed["question"],
             " → ".join(reviewed["names"]), reviewed["tier"], "", reviewed["hypothesis"]]
    lines.extend(f"{key} · {value}" for key, value in reviewed.get("summary", {}).items())
    for i, step in enumerate(reviewed["steps"], 1):
        lines += ["", f"{i}. {step['pair']}", " · ".join(step["flags"]) or "Forward quote available",
                  "Linked PMIDs: " + (", ".join(step["papers"]) or "none")]
        if step["null"]:
            lines.append("No-effect PMIDs: " + ", ".join(step["null"]))
        for q in step["quotes"]:
            match = {True: "Exact text", False: "Check wording", None: "Text unavailable"}[q.get("exact")]
            lines.append(f"{match} · {q['direction']} · {q['relation']} · PMID {q['pmid']} · {q['text']}")
    lines += ["", "Review first: " + reviewed["steps"][reviewed["weakest"]]["pair"],
              "Shared forward-quote PMIDs: " + (", ".join(reviewed["common"]) or "none"),
              "Check species, tissue, intervention and outcome before connecting studies.",
              "Shared papers do not establish mediation. A search with no hits does not establish novelty.",
              "", "PubMed screen: " + (screen["checked"] if screen else "not run")]
    for label, query in reviewed["queries"].items():
        lines += [label, query, pubmed_url(query)]
        if screen:
            result = screen["results"][label]
            lines.append(screen_summary(result))
            for pid in result.get("pmids", []):
                lines.append(f"https://pubmed.ncbi.nlm.nih.gov/{pid}/")
            for item in result.get("articles", []):
                lines.append(f"PMID {item['pmid']} · {item['title']}")
                if item["excerpt"]:
                    lines.append("Literal match only: " + item["excerpt"])
    return "\n".join(lines)


def screen_summary(result):
    if "error" in result:
        return result["error"]
    text = (f"{result['total']} hits · {result['screened']} screened · "
            f"{result['outside']} outside session · up to five shown")
    if result.get("warnings"):
        text += ". PubMed issued a query warning. Check term translation before interpreting."
    if result.get("pmids"):
        articles = result.get("articles", [])
        matches = sum(bool(a["excerpt"]) for a in articles)
        text += f". {len(articles)} records retrieved, {matches} with a sentence matching the terms."
    return text
