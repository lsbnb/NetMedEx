"""Build netmedex/data/gene_terms.json from the official HGNC complete set.

Maps approved human gene symbols (e.g. "METTL3" -> ["56339", "METTL3"]) to their
official NCBI Entrez Gene ID so NetMedEx's gene_ner.py can deterministically gap-fill
genes missed by PubTator3 NER using the exact same ``{entrez_id}_Gene`` node ID format.

Strict precision filters prevent common English words and ambiguous short acronyms
from ever entering the dictionary.
"""
from __future__ import annotations

import csv
import io
import json
import re
from pathlib import Path

import requests

HGNC_URL = "https://storage.googleapis.com/public-download-files/hgnc/tsv/tsv/hgnc_complete_set.txt"
OUT_PATH = Path(__file__).resolve().parent.parent / "netmedex" / "data" / "gene_terms.json"

# Common English words / clinical / statistical acronyms that happen to be HGNC symbols
_AMBIGUOUS_BLOCKLIST = frozenset({
    "IMPACT", "CLOCK", "LARGE", "LIGHT", "REST", "CELL", "GENE", "HAND", "HERO",
    "HOME", "HOPE", "IDEA", "KIND", "KING", "LATE", "LEAD", "LEAF", "LIFE", "LIKE",
    "LINE", "LINK", "LIST", "LIVE", "LOCK", "LONG", "LOOK", "LOOP", "LOVE", "LUNG",
    "MAKE", "MALE", "MARK", "MASK", "MASS", "MAST", "MATE", "MEAN", "MESH", "MILD",
    "MIND", "MINE", "MISS", "MODE", "MOOD", "MOON", "MORE", "MOST", "MOVE", "MUCH",
    "MUTE", "NAME", "NEAR", "NEAT", "NECK", "NEED", "NEST", "NEWS", "NEXT", "NICE",
    "NINE", "NODE", "NONE", "NORM", "NOSE", "NOTE", "NULL", "OPEN", "ORAL", "OVAL",
    "OVER", "PACE", "PACK", "PAGE", "PAIN", "PAIR", "PALE", "PALM", "PARK", "PART",
    "PASS", "PAST", "PATH", "PEAK", "PEAR", "PEER", "PICK", "PILE", "PILL", "PINE",
    "PINK", "PIPE", "PLAN", "PLAY", "PLOT", "PLUG", "PLUS", "POLE", "POLL", "POND",
    "POOL", "POOR", "PORE", "PORT", "POSE", "POST", "POUR", "PRAY", "PREY", "PROD",
    "PROP", "PULL", "PUMP", "PURE", "PUSH", "RACE", "RACK", "RAGE", "RAID", "RAIL",
    "RAIN", "RANK", "RARE", "RASH", "RATE", "READ", "REAL", "REAR", "REED", "REEL",
    "RELY", "RENT", "RICE", "RICH", "RIDE", "RING", "RIOT", "RIPE", "RISE", "RISK",
    "ROAD", "ROAR", "ROCK", "ROLE", "ROLL", "ROOF", "ROOM", "ROOT", "ROPE", "ROSE",
    "RULE", "RUSH", "RUST", "SAFE", "SAGE", "SAID", "SAIL", "SAKE", "SALE", "SALT",
    "SAME", "SAND", "SANE", "SAVE", "SCAN", "SCAR", "SEAL", "SEAM", "SEAT", "SEED",
    "SEEK", "SEEM", "SEEN", "SELF", "SELL", "SEND", "SENT", "SHED", "SHIP", "SHOE",
    "SHOP", "SHOT", "SHOW", "SHUT", "SICK", "SIDE", "SIGN", "SILK", "SING", "SINK",
    "SITE", "SIZE", "SKIN", "SKIP", "SLIM", "SLIP", "SLOT", "SLOW", "SNAP", "SNOW",
    "SOAK", "SOAP", "SOFT", "SOIL", "SOLD", "SOLE", "SOLO", "SOME", "SONG", "SOON",
    "SORE", "SORT", "SOUL", "SOUP", "SOUR", "SPAN", "SPAR", "SPIN", "SPOT", "STAR",
    "STAT", "STAY", "STEM", "STEP", "STIR", "STOP", "STUD", "SUCH", "SUIT", "SURE",
    "SURF", "SWAN", "SWAP", "SWIM", "TACK", "TAIL", "TAKE", "TALE", "TALK", "TALL",
    "TAME", "TANK", "TAPE", "TASK", "TEAM", "TEAR", "TECH", "TELL", "TEMP", "TEND",
    "TENT", "TERM", "TEST", "TEXT", "THAN", "THAT", "THEM", "THEN", "THEY", "THIN",
    "THIS", "THUS", "TICK", "TIDE", "TIDY", "TIER", "TILE", "TILL", "TILT", "TIME",
    "TINY", "TIRE", "TOAD", "TOLD", "TOLL", "TOMB", "TONE", "TOOK", "TOOL", "TORN",
    "TOSS", "TOUR", "TOWN", "TRAP", "TRAY", "TREE", "TRIM", "TRIO", "TRIP", "TRUE",
    "TUBE", "TUCK", "TUNA", "TUNE", "TURN", "TWIN", "TYPE", "UGLY", "UNDO", "UNIT",
    "UPON", "UREA", "URGE", "USED", "USER", "VAIN", "VALE", "VANE", "VARY", "VASE",
    "VAST", "VEIL", "VEIN", "VENT", "VERB", "VERY", "VEST", "VETO", "VIAL", "VICE",
    "VIEW", "VILE", "VINE", "VISA", "VOID", "VOLT", "VOTE", "WADE", "WAGE", "WAIT",
    "WAKE", "WALK", "WALL", "WAND", "WANE", "WANT", "WARD", "WARE", "WARM", "WARN",
    "WARP", "WASH", "WASP", "WATT", "WAVE", "WEAK", "WEAR", "WEED", "WEEK", "WEEP",
    "WELD", "WELL", "WENT", "WERE", "WEST", "WHAT", "WHEN", "WHIP", "WHOM", "WIDE",
    "WIFE", "WILD", "WILL", "WILT", "WIND", "WINE", "WING", "WINK", "WIPE", "WIRE",
    "WISE", "WISH", "WITH", "WOLF", "WOMB", "WOOD", "WOOL", "WORD", "WORE", "WORK",
    "WORM", "WORN", "WRAP", "WRIT", "YARD", "YARN", "YAWN", "YEAR", "YELL", "YOGA",
    "YOKE", "YOLK", "YOUR", "ZEAL", "ZERO", "ZEST", "ZINC", "ZONE", "ZOOM",
    # Clinical/biomedical ambiguous acronyms
    "AIDS", "ADHD", "COPD", "COVID", "ELISA", "FISH", "GWAS", "HPLC", "IC50",
    "MICE", "MOUSE", "RATS", "CELLS", "DRUG", "DOSE", "DATA", "INFO", "META",
    "CURE", "CANCER", "TUMOR", "BRAIN", "HEART", "LIVER", "BLOOD", "BONE",
    "SHEEP", "HUMAN", "ADULT", "CHILD", "GROUP", "STAGE", "GRADE", "SCORE",
    "SCALE", "INDEX", "RATIO", "LEVEL", "VALUE", "MODEL", "STUDY", "TRIAL",
    "COHORT", "SAMPLE", "PATIENT", "CONTROL", "PLACEBO", "VEHICLE", "SHAM",
    "MALES", "FEMALES", "YEARS", "MONTHS", "WEEKS", "DAYS", "HOURS",
})

_VALID_SYMBOL_RE = re.compile(r"^[A-Z][A-Z0-9-]{2,15}$")


def _load_system_english_words() -> set[str]:
    words: set[str] = set()
    for p in (Path("/usr/share/dict/words"), Path("/usr/share/dict/american-english")):
        if p.exists():
            for line in p.read_text(encoding="utf-8", errors="ignore").splitlines():
                w = line.strip()
                if w.isalpha() and w.islower() and len(w) >= 3:
                    words.add(w.upper())
    return words


def build_gene_terms() -> dict[str, list[str]]:
    print(f"Downloading official HGNC complete set from {HGNC_URL} ...")
    resp = requests.get(HGNC_URL, timeout=60)
    resp.raise_for_status()
    english_words = _load_system_english_words() | _AMBIGUOUS_BLOCKLIST
    print(f"Loaded {len(english_words)} English/ambiguous blocklist words.")

    reader = csv.DictReader(io.StringIO(resp.text), delimiter="\t")
    terms: dict[str, list[str]] = {}
    for row in reader:
        if row.get("status") != "Approved":
            continue
        if row.get("locus_group") not in {"protein-coding gene", "non-coding RNA"}:
            continue
        entrez = (row.get("entrez_id") or "").strip()
        symbol = (row.get("symbol") or "").strip()
        if not entrez.isdigit() or not symbol:
            continue
        if not _VALID_SYMBOL_RE.match(symbol):
            continue
        # Skip miRNAs (handled by mirna_ner.py with 5p/3p precision)
        if symbol.startswith("MIR") and any(c.isdigit() for c in symbol):
            continue
        has_digit = any(c.isdigit() for c in symbol)
        # Strict precision gate:
        # - Symbols with a digit (e.g. METTL3, TP53, STAT3, IL6, DNMT3A) are allowed at len >= 3
        # - Pure-alpha symbols must be len >= 4 AND not in the English dictionary / blocklist
        if not has_digit:
            if len(symbol) < 4 or symbol in english_words:
                continue
        elif symbol in _AMBIGUOUS_BLOCKLIST:
            continue

        terms[symbol] = [entrez, symbol]

    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    with OUT_PATH.open("w", encoding="utf-8") as fh:
        json.dump(terms, fh, separators=(",", ":"), sort_keys=True)
    print(f"Wrote {len(terms)} approved HGNC gene symbols -> {OUT_PATH} ({OUT_PATH.stat().st_size / 1024:.1f} KB)")
    return terms


if __name__ == "__main__":
    build_gene_terms()
