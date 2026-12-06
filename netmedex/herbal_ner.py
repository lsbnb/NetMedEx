"""Kampo & Traditional Chinese Medicine (TCM) herbal formula NER gap-fill.

PubTator3's Chemical NER focuses on single small-molecule compounds and routinely
omits multi-herb Kampo and TCM formulas (e.g., ``Ninjin-yoei-to (NYT)``,
``Yokukansan (YKS)``, ``Buyang Huanwu Decoction``, ``Danggui Shaoyao San``).
Without this step, papers studying herbal formulas only link generic terms like
``kampo medicine`` or omit the primary intervention from the network altogether.

This module provides deterministic, zero-LLM-cost formula recognition:
1. A curated dictionary unifying Japanese Kampo romaji, Chinese pinyin, and
   common English decoction/pill names under canonical ``HERBAL:<CODE>`` IDs.
2. High-precision pattern recognition for unlisted explicitly named formulas
   (e.g., ``<Name>, a Kampo medicine`` or ``<Name> Decoction/Formula/Granules``),
   skipping generic phrases like ``herbal formula`` or ``Chinese medicine``.
3. Per-article parenthetical abbreviation binding (e.g., ``Ninjin-yoei-to (NYT)``)
   so abbreviations are attached as node aliases without risking global acronym
   collisions (e.g., ``NYT`` in unrelated papers).
"""

from __future__ import annotations

import re
from collections.abc import Sequence

from netmedex.pubtator_data import PubTatorAnnotation

# (canonical_id, canonical_name, tuple_of_aliases)
_FORMULA_CATALOG: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    ("HERBAL:NYT", "Ninjin-yoei-to", (
        "ninjin-yoei-to", "ninjinyoeito", "ninjin yoei to", "ninjin'yoeito",
        "renshen yangrong tang", "ren-shen-yang-rong-tang", "renshen yangrong decoction",
        "renshen yangrong",
    )),
    ("HERBAL:YKS", "Yokukansan", (
        "yokukansan", "yoku-kan-san", "yokukan-san", "yi-gan san", "yigan san",
        "yi gan san", "yigansan", "tj-54",
    )),
    ("HERBAL:YKSCH", "Yokukansankachimpihange", (
        "yokukansankachimpihange", "yokukansan-ka-chimpihange", "tj-83",
    )),
    ("HERBAL:KKT", "Kamikihito", (
        "kamikihito", "kami-kihi-to", "kami kihi to", "jiawei guipi tang",
        "jiawei guipi decoction", "tj-137",
    )),
    ("HERBAL:KHT", "Kihito", (
        "kihito", "kihi-to", "guipi tang", "guipi decoction", "gui-pi-tang",
    )),
    ("HERBAL:CTS", "Chotosan", (
        "chotosan", "choto-san", "gouteng san", "diaoteng san", "tj-47",
    )),
    ("HERBAL:HMG", "Hachimijiogan", (
        "hachimijiogan", "hachimi-jio-gan", "bawei dihuang wan", "bawei dihuang pill",
        "jinkui shenqi wan", "tj-7",
    )),
    ("HERBAL:DSS", "Danggui Shaoyao San", (
        "danggui shaoyao san", "danggui-shaoyao-san", "danggui shaoyao powder",
        "tokishakuyakusan", "toki-shakuyaku-san", "tj-23",
    )),
    ("HERBAL:KXS", "Kai-Xin-San", (
        "kai-xin-san", "kaixinsan", "kai xin san", "kaixin powder", "kaixin san",
    )),
    ("HERBAL:BHD", "Buyang Huanwu Decoction", (
        "buyang huanwu decoction", "buyang huanwu tang", "buyang huanwu",
    )),
    ("HERBAL:HLJDT", "Huanglian Jiedu Decoction", (
        "huanglian jiedu decoction", "huanglian jiedu tang", "huang-lian-jie-du",
        "oren-gedoku-to", "orengedokuto", "tj-15",
    )),
    ("HERBAL:LWDHW", "Liuwei Dihuang Wan", (
        "liuwei dihuang wan", "liuwei dihuang pill", "liuwei dihuang decoction",
        "liu-wei-di-huang", "rokumigan", "tj-87",
    )),
    ("HERBAL:SZRT", "Suanzaoren Decoction", (
        "suanzaoren decoction", "suanzaoren tang", "sansoninto", "tj-103",
    )),
    ("HERBAL:BZYQT", "Buzhong Yiqi Decoction", (
        "buzhong yiqi decoction", "buzhong yiqi tang", "hochuekkito",
        "hochu-ekki-to", "tj-41",
    )),
    ("HERBAL:JZD", "Juzentaihoto", (
        "juzentaihoto", "juzen-taiho-to", "shiquan dabu tang",
        "shiquan dabu decoction", "tj-48",
    )),
    ("HERBAL:XYS", "Xiaoyao San", (
        "xiaoyao san", "xiaoyaosan", "xiao-yao-san", "kamishoyosan",
        "kami-shoyo-san", "tj-24",
    )),
    ("HERBAL:RKT", "Rikkunshito", (
        "rikkunshito", "rikkunshi-to", "liujunzi tang", "liujunzi decoction", "tj-43",
    )),
    ("HERBAL:GTS", "Goshajinkigan", (
        "goshajinkigan", "gosha-jinki-gan", "jisheng shenqi wan", "tj-107",
    )),
    ("HERBAL:SMY", "Shengmai San", (
        "shengmai san", "shengmai powder", "shengmai injection", "shengmai yin",
        "sheng-mai-san",
    )),
    ("HERBAL:FZXS", "Fufang Danshen", (
        "fufang danshen", "compound danshen", "compound danshen dripping pills",
    )),
    ("HERBAL:QKL", "Qingkailing", ("qingkailing", "qingkailing injection")),
    ("HERBAL:XNJ", "Xingnaojing", ("xingnaojing", "xingnaojing injection")),
    ("HERBAL:SJT", "Shijunzi Decoction", (
        "shijunzi decoction", "shijunzi tang", "shikunshito",
    )),
    ("HERBAL:SWT", "Siwu Decoction", (
        "siwu decoction", "siwu tang", "shimotsuto",
    )),
    ("HERBAL:SJS", "Sini San", (
        "sini san", "sini decoction", "sini tang", "shigyakusan",
    )),
    ("HERBAL:WLT", "Wendan Decoction", (
        "wendan decoction", "wendan tang", "untanto",
    )),
    ("HERBAL:XXT", "Xuefu Zhuyu Decoction", (
        "xuefu zhuyu decoction", "xuefu zhuyu tang",
    )),
    ("HERBAL:YGJ", "Yiguanjian", ("yiguanjian", "yiguanjian decoction")),
    ("HERBAL:ZGW", "Zuogui Wan", ("zuogui wan", "zuogui pill", "zuogui decoction")),
    ("HERBAL:YGW", "Yougui Wan", ("yougui wan", "yougui pill", "yougui decoction")),
    ("HERBAL:EGB761", "EGb 761", ("egb 761", "egb761", "ginkgo biloba extract")),
    ("HERBAL:SGY", "Shaoyao Gancao Decoction", (
        "shaoyao gancao decoction", "shaoyao gancao tang", "shakuyakukanzoto", "tj-68",
    )),
    ("HERBAL:KGT", "Kakkonto", (
        "kakkonto", "kakkon-to", "gegen tang", "gegen decoction", "tj-1",
    )),
    ("HERBAL:SCT", "Shosaikoto", (
        "shosaikoto", "sho-saiko-to", "xiaochaihu tang", "xiaochaihu decoction", "tj-9",
    )),
    ("HERBAL:DKT", "Daikenchuto", (
        "daikenchuto", "dai-kenchu-to", "dajianzhong tang", "tj-100",
    )),
    ("HERBAL:GRT", "Goreisan", (
        "goreisan", "gorei-san", "wuling san", "wuling powder", "tj-17",
    )),
    ("HERBAL:KST", "Keishibukuryogan", (
        "keishibukuryogan", "keishi-bukuryo-gan", "guizhi fuling wan",
        "guizhi fuling pill", "tj-25",
    )),
    ("HERBAL:BYS", "Bushen Yizhi Formula", (
        "bushen yizhi", "bushen yizhi formula", "bushen yizhi decoction",
    )),
    ("HERBAL:DHYZ", "Dihuang Yinzi", ("dihuang yinzi", "dihuang yinzi decoction")),
    ("HERBAL:YQFZ", "Yiqi Congming Decoction", (
        "yiqi congming decoction", "yiqi congming tang",
    )),
    ("HERBAL:QFY", "Qifu Yin", ("qifu yin", "qifuyin")),
    ("HERBAL:TGS", "Tianma Gouteng Decoction", (
        "tianma gouteng decoction", "tianma gouteng yin",
    )),
    ("HERBAL:AGNHW", "Angong Niuhuang Wan", (
        "angong niuhuang wan", "angong niuhuang pill",
    )),
    ("HERBAL:YDW", "Yizhi Decoction", (
        "yizhi decoction", "yizhi tang", "yizhi capsule",
    )),
    ("HERBAL:SQFZ", "Shenqi Fuzheng", (
        "shenqi fuzheng", "shenqi fuzheng injection",
    )),
)

_ALIAS_TO_FORMULA: dict[str, tuple[str, str]] = {}
for _fid, _cname, _aliases in _FORMULA_CATALOG:
    for _al in _aliases:
        _ALIAS_TO_FORMULA[_al.lower()] = (_fid, _cname)

# Longest aliases first so multi-word names match before shorter prefixes.
_SORTED_ALIASES = sorted(_ALIAS_TO_FORMULA.keys(), key=len, reverse=True)
_DICT_RE = re.compile(
    r"(?<![A-Za-z0-9])(" + "|".join(re.escape(a) for a in _SORTED_ALIASES) + r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)

# High-precision pattern for unlisted Kampo/TCM formulas explicitly suffixed in title/abstract.
_DYNAMIC_FORMULA_RE = re.compile(
    r"\b([A-Z][a-z]+(?:[- ][A-Za-z][a-z]+){1,3}\s+(?:Decoction|Formula|Granules|Capsules|Pill|Pills|Tang|San|Wan))\b"
)
_KAMPO_APPOSITIVE_RE = re.compile(
    r"\b([A-Z][a-z]{3,}(?:-[a-z]+){0,4})\s*(?:\([A-Z0-9-]{2,8}\))?\s*,\s*a\s+(?:traditional\s+)?[Kk]ampo\s+medicine\b"
)
_INLINE_ABBR_RE = re.compile(r"^\s*\(([A-Z][A-Z0-9-]{1,9})\)")

_GENERIC_DYNAMIC_PREFIXES = {
    "chinese", "herbal", "traditional", "kampo", "japanese", "korean", "asian",
    "classic", "classical", "modified", "combined", "compound", "decoction",
    "extract", "medicine", "medicinal", "clinical", "oral", "novel", "new",
    "this", "the", "these", "standard", "control", "placebo", "active",
}


def _norm_key(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", str(text or "").lower()).strip()


def lookup_herbal_formula(text: str) -> tuple[str, str] | None:
    """Return ``(canonical_id, canonical_name)`` if ``text`` matches a known formula."""
    low = str(text or "").strip().lower()
    if not low:
        return None
    if low in _ALIAS_TO_FORMULA:
        return _ALIAS_TO_FORMULA[low]
    norm = _norm_key(low)
    for alias, pair in _ALIAS_TO_FORMULA.items():
        if _norm_key(alias) == norm:
            return pair
    return None


def _slug_formula_id(name: str) -> str:
    slug = re.sub(r"[^A-Z0-9]+", "_", name.upper()).strip("_")[:40]
    return f"HERBAL:{slug}"


def _is_valid_dynamic_formula(name: str) -> bool:
    tokens = re.findall(r"[A-Za-z]+", name)
    if len(tokens) < 2 or len(tokens) > 5:
        return False
    lead = tokens[0].lower()
    if lead in _GENERIC_DYNAMIC_PREFIXES:
        return False
    if all(t.lower() in _GENERIC_DYNAMIC_PREFIXES or t.lower() in {
        "decoction", "formula", "granules", "capsules", "pill", "pills", "tang", "san", "wan",
    } for t in tokens):
        return False
    return True


def find_herbal_formula_annotations(
    pmid: str,
    title: str | None,
    abstract: str | None,
    existing_annotations: Sequence[PubTatorAnnotation] | None = None,
) -> tuple[list[PubTatorAnnotation], dict[str, set[str]]]:
    """Find Kampo / TCM herbal formula mentions in title + abstract.

    Returns ``(annotations, aliases_by_mesh)`` where ``aliases_by_mesh`` maps each
    detected formula ID (e.g. ``HERBAL:NYT``) to surface forms and inline
    abbreviations (e.g. ``{"Ninjin-yoei-to", "NYT"}``) observed in this article.
    """
    full_text = f"{title or ''}\n{abstract or ''}".strip()
    if not full_text:
        return [], {}

    existing_spans = [
        (a.start, a.end)
        for a in (existing_annotations or ())
        if isinstance(a.start, int) and isinstance(a.end, int)
    ]

    def _overlaps(start: int, end: int) -> bool:
        return any(s < end and start < e for s, e in existing_spans)

    annotations: list[PubTatorAnnotation] = []
    aliases_by_mesh: dict[str, set[str]] = {}
    seen_spans: list[tuple[int, int]] = []

    def _emit(mesh_id: str, canonical_name: str, start: int, end: int, surface: str) -> None:
        if any(s < end and start < e for s, e in seen_spans):
            return
        if _overlaps(start, end):
            return
        seen_spans.append((start, end))
        annotations.append(
            PubTatorAnnotation(
                pmid=str(pmid),
                start=start,
                end=end,
                name=canonical_name,
                identifier_name=canonical_name,
                type="Chemical",
                mesh=mesh_id,
            )
        )
        bag = aliases_by_mesh.setdefault(mesh_id, set())
        bag.add(canonical_name)
        bag.add(surface)
        tail = full_text[end : end + 16]
        abbr_m = _INLINE_ABBR_RE.match(tail)
        if abbr_m:
            bag.add(abbr_m.group(1))

    # Collect candidates from all 3 passes, then pick longest non-overlapping spans
    # (dict priority on equal span length) so "Jiannao Yizhi Decoction" is never
    # truncated to a shorter catalog substring like "Yizhi Decoction".
    candidates: list[tuple[int, int, int, str, str, str]] = []

    # 1) Curated dictionary matches (priority 0)
    for m in _DICT_RE.finditer(full_text):
        hit = _ALIAS_TO_FORMULA.get(m.group(1).lower())
        if hit:
            candidates.append((m.start(1), m.end(1), 0, hit[0], hit[1], m.group(1)))

    # 2) Unlisted Kampo appositives ("<Name> (ABBR), a Kampo medicine", priority 1)
    for m in _KAMPO_APPOSITIVE_RE.finditer(full_text):
        surface = m.group(1).strip()
        known = lookup_herbal_formula(surface)
        if known:
            candidates.append((m.start(1), m.end(1), 0, known[0], known[1], surface))
        elif len(surface) >= 5:
            candidates.append((m.start(1), m.end(1), 1, _slug_formula_id(surface), surface, surface))

    # 3) Unlisted explicit formula suffixes ("<Name> Decoction/Formula/Granules/Pill/Tang/San/Wan", priority 2)
    for m in _DYNAMIC_FORMULA_RE.finditer(full_text):
        surface = m.group(1).strip()
        if not _is_valid_dynamic_formula(surface):
            continue
        known = lookup_herbal_formula(surface)
        if known:
            candidates.append((m.start(1), m.end(1), 0, known[0], known[1], surface))
        else:
            candidates.append((m.start(1), m.end(1), 2, _slug_formula_id(surface), surface, surface))

    candidates.sort(key=lambda c: (-(c[1] - c[0]), c[2], c[0]))
    for start, end, _prio, mesh_id, canonical_name, surface in candidates:
        _emit(mesh_id, canonical_name, start, end, surface)

    return annotations, aliases_by_mesh
