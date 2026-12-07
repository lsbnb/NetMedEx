"""Presentation helpers for assistant replies in the chat panel.

Pure text functions (no Dash), used by components.chat.create_message_component:

- number_citations: PMID citations become numbered links [1], [2] ... in order of first
  appearance, with the paper title as the hover text; the reference list uses the same order.
- split_layers: a Full-mode reply ("## Layer 1 — ..." ... "## Layer 5 — ...", or the translated
  section titles) is split into its sections so the panel can show a summary on top and
  collapse the inference layers.
- summary_from_layers: the first sentences of Layer 4 (the integrated summary), shown first.
- pull_quotes: Direct Quote lines are taken out of the bullet list and shown together,
  collapsed, under the section.

The reply text itself is not changed: copy / export / history keep the model's full text.
"""

from __future__ import annotations

import re

# A PMID citation as the models write it: [PMID:123], PMID: 123, [12345678], (PMID 123) ...
# Never match 7-digit identifiers embedded in names like circ_0001944 or GSE1234567.
PMID_RE = re.compile(
    r"(?i)(?<![A-Za-z0-9_])(?:\[?\(?(pmid[:：\s]?\s*)|[\[(])([1-9]\d{6,9})\)?\]?(?:\s*\((https?://\S+)\))?"
)
_PMID_ONLY = re.compile(r"(?i)(?:pmid[:：\s]?\s*)(\d{7,10})|\[(\d{7,10})\]")

# Section titles (English and the translations the system prompt asks for).
_LAYER_TITLES = {
    1: ("evidence-based answer", "直接文獻證據", "直接的文献エビデンス", "직접 문헌 증거"),
    2: ("association", "speculative inference", "關聯推論", "关联推论", "関連推論", "연관 추론"),
    3: ("causal", "因果生物機制", "因果机制", "因果メカニズム", "인과 메커니즘"),
    4: ("integrated summary", "final integrated summary", "整合摘要", "統合サマリー", "통합 요약"),
    5: ("suggested follow-up", "suggested questions", "建議問題", "推奨フォローアップ", "권장 후속"),
}
_HEADER_RE = re.compile(r"^#{2}\s+(.+?)\s*$", re.MULTILINE)
_LAYER_NO_RE = re.compile(r"(?i)\blayer\s*([1-5])\b|第\s*([一二三四五1-5])\s*層")
_CJK_NO = {"一": 1, "二": 2, "三": 3, "四": 4, "五": 5}

PLAIN_TITLES = {
    "English": {1: "Direct evidence", 2: "Possible associations (inference)", 3: "Mechanistic hypotheses",
                4: "Full summary", 5: "Follow-up questions"},
    "Traditional Chinese": {1: "直接證據", 2: "可能的關聯（推論）", 3: "機制假說", 4: "完整總結", 5: "延伸問題"},
}
UI_LABELS = {
    "English": {"summary": "Key takeaway", "inferred": "Inference — not stated directly by any single paper",
                "quotes": "Original quotes", "refs": "References"},
    "Traditional Chinese": {"summary": "重點摘要", "inferred": "推論內容，非單一文獻直接證實",
                            "quotes": "原文引句", "refs": "參考文獻"},
}


def labels(language: str | None) -> dict:
    return UI_LABELS.get(language or "English", UI_LABELS["English"])


def cited_pmids(text: str) -> list[str]:
    """PMIDs in order of first appearance."""
    seen: dict[str, None] = {}
    for m in PMID_RE.finditer(text or ""):
        seen.setdefault(m.group(2), None)
    return list(seen)


def _title_attr(pmid: str, titles: dict | None) -> str:
    t = (titles or {}).get(pmid) or ""
    t = re.sub(r"\s+", " ", str(t)).replace('"', "'").replace("\\", "/").strip()
    if len(t) > 160:
        t = t[:157] + "..."
    return f"PMID {pmid}: {t}" if t else f"PMID {pmid}"


def number_citations(text: str, order: list[str], titles: dict | None = None) -> str:
    """Replace each PMID citation with a direct clickable PMID:xxxxxxxx Markdown link."""

    def repl(m: re.Match) -> str:
        pmid = m.group(2)
        url = f"https://pubmed.ncbi.nlm.nih.gov/{pmid}/"
        return f' [PMID:{pmid}]({url} "{_title_attr(pmid, titles)}") '

    out = PMID_RE.sub(repl, text or "")
    link = r'\[PMID:\d+\]\(\S+(?: "[^"]*")?\)'
    # Join adjacent citations cleanly with a single space: "PMID:1 ; PMID:2" -> "PMID:1 PMID:2"
    out = re.sub(rf"({link})\s*[;,]?\s*(?=\[PMID:\d+\]\()", r"\1 ", out)
    # Remove stray outer brackets that wrapped a group of PMIDs: "[ PMID:1 PMID:2 ]"
    out = re.sub(r"\[\s+(?=\[PMID:\d+\]\()", "", out)
    out = re.sub(rf"({link})\s+\]", r"\1", out)
    # No space between a PMID link and punctuation after it
    out = re.sub(rf"({link})\s+(?=[.,;:!?)。，；：、）])", r"\1", out)
    # Collapse duplicate spaces introduced around inline citations
    out = re.sub(r"  +(?=\[PMID:\d+\]\()", " ", out)
    return out


def _layer_of(title: str) -> int | None:
    m = _LAYER_NO_RE.search(title)
    if m:
        g = m.group(1) or m.group(2)
        return int(_CJK_NO.get(g, g))
    low = title.lower()
    for n, keys in _LAYER_TITLES.items():
        if any(k in low for k in keys):
            return n
    return None


def split_layers(text: str) -> tuple[str, list[dict]] | None:
    """(text before the first layer, [{layer, title, body}]) or None if not a layered reply."""
    heads = [(m, _layer_of(m.group(1))) for m in _HEADER_RE.finditer(text or "")]
    heads = [(m, n) for m, n in heads if n]
    if len({n for _, n in heads}) < 2 or not any(n == 1 for _, n in heads):
        return None
    pre = text[:heads[0][0].start()].strip()
    sections = []
    for i, (m, n) in enumerate(heads):
        end = heads[i + 1][0].start() if i + 1 < len(heads) else len(text)
        title = re.sub(r"(?i)^\s*(?:layer\s*[1-5]|第\s*[一二三四五1-5]\s*層)\s*[—–:：-]*\s*", "", m.group(1))
        sections.append({"layer": n, "title": title.strip(" *#") or m.group(1), "body": text[m.end():end].strip()})
    return pre, sections


_SENT_RE = re.compile(r"(?<=[.!?。！？])\s+(?=\S)")


def summary_from_layers(sections: list[dict], max_sentences: int = 3, max_chars: int = 700) -> str:
    """First sentences of Layer 4; else a bold core-conclusion paragraph at the top of Layer 1."""
    for s in sections:
        if s["layer"] == 4 and s["body"]:
            para = next((p.strip() for p in re.split(r"\n\s*\n", s["body"]) if p.strip()
                         and not p.strip().startswith(("#", "|", "```"))), "")
            sents = _SENT_RE.split(para)
            out = ""
            for x in sents[:max_sentences]:
                if out and len(out) + len(x) > max_chars:
                    break
                out = f"{out} {x}".strip()
            return out
    for s in sections:
        if s["layer"] == 1:
            first = next((p.strip() for p in re.split(r"\n\s*\n", s["body"]) if p.strip()), "")
            if first.startswith("**") and not first.startswith(("•", "-", "*  ")):
                return first
    return ""


_QUOTE_LINE = re.compile(
    r"^\s*[-*•]\s*\*\*(?:Direct Quote|原文引述|原文引用|원문 인용)\*\*[^:：\n]*[:：]\s*(.+?)\s*$",
    re.IGNORECASE | re.MULTILINE)
_TOP_BULLET = re.compile(r"^(?:•|[-*])\s+\S")
_EVIDENCE_LINE = re.compile(r"(?i)\*\*(?:Evidence Source|文獻來源|文献ソース|문헌 출처)\*\*")


def pull_quotes(body: str) -> tuple[str, list[dict]]:
    """Remove Direct Quote sub-bullets; return them with the finding they belong to."""
    quotes: list[dict] = []
    kept: list[str] = []
    finding, cites = "", ""
    for line in body.split("\n"):
        if _TOP_BULLET.match(line):
            finding = re.sub(r"[*_`]", "", line.lstrip("•-* ")).strip()
            cites = ""
        if _EVIDENCE_LINE.search(line):
            cites = " ".join(f"[PMID:{a or b}]" for a, b in _PMID_ONLY.findall(line))
        m = _QUOTE_LINE.match(line)
        if m:
            q = m.group(1).strip()
            if not q.startswith("*"):
                q = f"*{q}*"
            quotes.append({"finding": finding[:140], "quote": q, "cites": cites})
            continue
        kept.append(line)
    return "\n".join(kept), quotes


def quotes_markdown(quotes: list[dict]) -> str:
    lines = []
    for q in quotes:
        head = f"**{q['finding']}**" if q["finding"] else ""
        lines.append(f"- {head} {q['cites']}".rstrip() + f"\n  {q['quote']}")
    return "\n".join(lines)


_MODE_TAG = re.compile(r"^\s*\**\s*\\?\[(?:Direct Answer|直接回答|직접 답변)\\?\]\s*\**\s*", re.IGNORECASE)


def strip_mode_tag(text: str) -> str:
    """Drop the Compact-mode "[Direct Answer]" tag the prompt puts at the start of a reply."""
    return _MODE_TAG.sub("", text or "", count=1)


# ---- empty-layer boilerplate ---------------------------------------------------------------------
_NO_PATH_SENTENCE = re.compile(
    r"^\s*\**\s*(?:No (?:relevant )?(?:claim-safe )?graph(?:-based)? (?:inference |association )?paths?(?: are)?"
    r"(?: (?:relevant|available))?[^.\n]*?\.|"
    r"(?:目前)?(?:沒有|無)(?:相關的?)?圖譜(?:推論)?路徑[^。\n]*。)\s*\**\s*",
    re.IGNORECASE)


def drop_empty_layer_note(body: str) -> str:
    """Remove a leading "No graph inference paths relevant to this question." sentence; an empty
    result means the layer had nothing else to say and is hidden."""
    return _NO_PATH_SENTENCE.sub("", body or "", count=1).strip()


# ---- entity buttons ------------------------------------------------------------------------------
_NOT_ENTITY = {
    "evidence source", "key finding", "direct quote", "causal path", "graph path", "hypothesis",
    "human", "animal", "in vitro", "in vivo", "in silico", "clinical", "review", "original research",
    "clinical study", "evidence status", "weakest link", "overall causal confidence", "implication",
    "direct answer", "testable prediction", "suggested validation", "alternative biological explanations",
    "alternative explanations", "evidence per edge", "path confidence", "causal chain", "evidence table",
    "mechanistic claim", "speculative reason", "causal confidence", "core conclusion", "summary",
    "what is directly supported", "what is inferred", "what is a mechanistically plausible hypothesis",
    "patients", "patient", "humans", "cells", "mice", "rats", "study", "studies", "disease", "treatment",
    "population", "populations", "frequency", "localization", "retention", "expression", "levels", "level",
    "risk", "effect", "effects", "role", "function", "mechanism", "pathway", "outcome", "outcomes", "therapy",
}
_RELATION_WORD = re.compile(
    r"^(?:may|might|can|could|is|are|was|were|be|not|no|and|or|the|a|an|via|through|"
    r"increases?|decreases?|reduces?|inhibits?|activates?|regulates?|induces?|promotes?|causes?|"
    r"suppresses?|associated|correlates?|treats?|affects?|binds?|leads?|results?)\b",
    re.IGNORECASE)


def is_entity_label(text: str) -> bool:
    """A name worth a "highlight in network" button: not a section label, relation or fragment."""
    s = (text or "").strip(" .,:;*_`'\"()[]-—→")
    if len(s) < 2 or not re.search(r"[A-Za-z一-鿿]", s):
        return False
    low = s.lower()
    if low in _NOT_ENTITY or re.match(r"^(?:layer|hypothesis|step|q)\s*\d", low):
        return False
    return not _RELATION_WORD.match(s)


# ---- plain wording (display only) ----------------------------------------------------------------
# Internal pipeline terms the model sometimes writes; quoted text is never changed.
_JARGON = [
    (re.compile(r"\b(?:the )?(?:supplied|provided) abstracts\b", re.I), "the retrieved abstracts"),
    (re.compile(r"\b(?:the )?(?:supplied|provided) abstract\b", re.I), "the abstract"),
    (re.compile(r"\b(?:the )?(?:supplied|provided|available) context\b", re.I), "the retrieved studies"),
    (re.compile(r"\b(?:the )?CONTEXT\b"), "the retrieved studies"),
    (re.compile(r"\bgraph-supported\b", re.I), "network-linked"),
    (re.compile(r"\bclaim-safe\s+", re.I), "well-supported "),
    (re.compile(r"\b(?:designated |marked )?retrieval-only\b", re.I), "only weakly supported"),
    (re.compile(r"(?:所)?提供的(?:上下文|脈絡|摘要)"), "檢索到的文獻"),
]
_QUOTED = re.compile(r'("[^"\n]{8,}"|“[^”\n]{8,}”|「[^」\n]{4,}」)')
_CONFIDENCE = re.compile(
    r"((?:Overall\s+)?(?:Path|Causal)\s+Confidence|路徑信心度|因果信心度|整體因果信心度)"
    r"(\s*(?:\*\*)?\s*[:：]\s*(?:\*\*)?\s*)(0?\.\d+|1(?:\.0+)?)\b(?!\s*\))",
    re.I)
_LEVELS = {"English": ("Low", "Moderate", "High"), "Traditional Chinese": ("低", "中", "高")}


def _match_case(src: str, repl: str) -> str:
    return repl[:1].upper() + repl[1:] if src[:1].isupper() and repl[:1].islower() else repl


def plain_wording(text: str, language: str | None = None) -> str:
    """Replace internal pipeline terms with plain words and give bare confidence numbers a level
    (0.62 -> "Moderate (0.62)"). Display only: quotes are left as written."""
    levels = _LEVELS.get(language or "English", _LEVELS["English"])

    def conf(m: re.Match) -> str:
        v = float(m.group(3))
        lvl = levels[0] if v < 0.4 else levels[1] if v < 0.7 else levels[2]
        return f"{m.group(1)}{m.group(2)}{lvl} ({m.group(3)})"

    parts = _QUOTED.split(text or "")
    for i in range(0, len(parts), 2):  # even parts are outside quotes
        seg = parts[i]
        for rx, repl in _JARGON:
            seg = rx.sub(lambda m, r=repl: _match_case(m.group(0), r), seg)
        parts[i] = _CONFIDENCE.sub(conf, seg)
    return "".join(parts)


# ---- study-type badges (display only) ------------------------------------------------------------
# chat.py turns the model's [Human] / [Animal/In vitro] labels into **(...)**; here they become
# "#study-<kind>" Markdown links that index.css draws as small, non-clickable colored badges.
_STUDY_LABEL = re.compile(
    r"\*\*\(((?:Human|Animal|In vitro|In vivo|Clinical|人類|動物|細胞|ヒト|인간|동물)[^)\n]{0,100})\)\*\*",
    re.IGNORECASE)
_HUMAN = re.compile(r"(?i)human|clinical|patient|人類|臨床|ヒト|인간")
_NONHUMAN = re.compile(r"(?i)animal|in vitro|in vivo|cell|mouse|mice|rat|動物|細胞|동물")
_UNSTATED = re.compile(r"(?i)not stated|unspecified|unclear|未註明|未說明|不明")
_BADGE_TEXT = {
    "English": {"human": "Human", "nonhuman": "Animal / In vitro", "mixed": "Human + Animal / In vitro"},
    "Traditional Chinese": {"human": "人類", "nonhuman": "動物／細胞", "mixed": "人類＋動物／細胞"},
}
_BADGE_ICON = {"human": "👥", "nonhuman": "🐁", "mixed": "👥🐁"}


def study_kind(label: str) -> tuple[str | None, bool]:
    """('human' | 'nonhuman' | 'mixed' | None, unstated) from a study-type label."""
    main = re.split(r"[;:]| - |，|：", label, maxsplit=1)[0]
    h, n = bool(_HUMAN.search(main)), bool(_NONHUMAN.search(main))
    kind = "mixed" if h and n else "human" if h else "nonhuman" if n else None
    return kind, bool(_UNSTATED.search(label))


def study_badges(text: str, language: str | None = None) -> str:
    names = _BADGE_TEXT.get(language or "English", _BADGE_TEXT["English"])

    def repl(m: re.Match) -> str:
        label = m.group(1).strip()
        kind, unstated = study_kind(label)
        if kind is None:
            return m.group(0)
        tip = re.sub(r"\s+", " ", label).replace('"', "'")
        anchor = f"#study-{kind}" + ("-unstated" if unstated else "")
        return f'[{_BADGE_ICON[kind]} {names[kind]}]({anchor} "Study type: {tip}")'

    return _STUDY_LABEL.sub(repl, text or "")
