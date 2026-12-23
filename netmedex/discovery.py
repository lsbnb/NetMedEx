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


def review(graph, path, *, chinese=False):
    info = PathEvidence(graph).describe(path)
    names = labels(graph, path)
    steps = []
    for (a, b), step in zip(pairwise(names), info["steps"], strict=True):
        flags = []
        if not step["forward"]:
            flags.append("No aligned forward quote")
        if step["reverse"]:
            flags.append("Reverse direction reported")
        if step["mixed"]:
            flags.append("Opposing signs")
        if step["null"]:
            flags.append("No-effect annotation")
        quotes = [
            {"direction": "Forward" if forward else "Reverse", "relation": rel,
             "pmid": pid, "text": text, "exact": _quote_match(graph, pid, text)}
            for (forward, rel, pid), text in sorted(step["quotes"].items())
        ]
        if any(q["exact"] is False for q in quotes):
            flags.append("No continuous match in stored title or abstract")
        if any(q["exact"] is None for q in quotes):
            flags.append("Source text incomplete")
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
    hypothesis = (f"Does {middle} mediate the relationship between {names[0]} and {names[-1]}?"
                  if middle else f"Does {names[0]} affect {names[-1]}?")
    metrics = signals(graph, path, info)
    a, c = names[0], names[-1]
    if chinese:
        hypothesis = (f"「{middle}」是否介導「{a}」與「{c}」之間的關聯？"
                      if middle else f"「{a}」是否影響「{c}」？")
    def tr(en, zh):
        return zh if chinese else en

    warnings = []
    if metrics["mismatch"]:
        warnings.append(metrics["mismatch"])
    if metrics["review_only"]:
        warnings.append(tr("Review articles only", "僅綜述文獻"))
    if metrics["caution"]:
        warnings.append(tr("Check reverse, mixed or null evidence", "有反向、相反或無效果的註記"))
    if any(not species for species in info["species_by_step"]):
        warnings.append(tr("Species information incomplete", "物種資訊不完整"))
    if metrics["separate"]:
        warnings.append(tr("No paper links every step", "沒有同一篇文獻連結所有步驟"))
    if middle:
        prediction = tr(
            f"One prediction to assess is whether the association between {a} and {c} weakens after "
            f"accounting for {middle} in comparable studies. Attenuation alone cannot establish mediation.",
            f"在可比較的研究中納入「{middle}」後，「{a}」與「{c}」的關聯是否減弱？"
            "即使減弱，也無法單憑此點確認中介作用。")
    else:
        prediction = tr(f"Is the association between {a} and {c} reproducible in independent reports?",
                        f"其他獨立研究是否也觀察到「{a}」與「{c}」的關聯？")
    summary = {
        tr("Evidence", "現有證據"): tr(
            f'{metrics["quoted"]}/{len(steps)} steps with forward quotes · {metrics["linked"]} distinct PMIDs',
            f'{len(steps)} 步中有 {metrics["quoted"]} 步具方向引句，共 {metrics["linked"]} 篇不同文獻'),
        tr("Review first", "優先核對"): steps[weakest]["pair"] + " · " + tr(
            "Check direction and study context", "核對方向與研究情境"),
        tr("Context", "情境與限制"): " · ".join(warnings) or tr(
            "Compare tissue, population and outcome", "請核對組織、族群與結果指標"),
        tr("Prediction to check", "待檢驗的預測"): prediction,
    }
    coverage = semantic_coverage(graph)
    if coverage:
        summary[tr("Semantic coverage", "語意關聯涵蓋率")] = tr(
            f"{coverage[0]} of {coverage[1]} session papers have retained semantic edges.",
            f"圖譜內 {coverage[1]} 篇文獻中，有 {coverage[0]} 篇保留至少一條語意關聯。")
    if middle:
        summary[tr("Session graph", "本次圖譜")] = (
            tr("Endpoints already linked", "兩端已有連線") if metrics["direct"]
            else tr("No endpoint edge here. Novelty unknown", "圖內未見兩端直接連線，新穎性未知"))
    if not metrics["quoted"]:
        summary[tr("Evidence gap", "證據缺口")] = tr(
            "No step has a matching directional quote. Treat mediation as an open question.",
            "各步驟都缺少符合方向的引句，尚無法判定中介關係。")
    return dict(summary=summary, metrics=metrics, question=next(iter(question_texts(graph.graph)), graph.graph.get("question", "")),
                names=names, tier=TIERS[info["tier"]], hypothesis=hypothesis, steps=steps,
                weakest=weakest, common=sorted(info["common"]), queries=queries)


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
