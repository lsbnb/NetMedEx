"""Scientific Auditor (Critic) Agent for NetMedEx V2 Chat reports.

Runs a bounded second-pass audit (using the user's configured Verifier LLM —
same provider/different model, cross-provider, or main LLM fallback) to catch
common scientific rigor issues in synthesized 5-layer biomedical reports:

1. Review-only PMIDs promoted into Layer 3 Causal Paths.
2. Composite formulations (e.g. RSV-SeNPs) conflated with single compounds or
   unrelated-compound background studies mixed into direct drug claims.
3. Computational / network pharmacology predictions (In silico) merged with
   wet-lab or clinical results.
4. Uncalibrated superlatives, uncalibrated decimal confidence scores (e.g. 0.25),
   Layer 2 <-> Layer 3 self-contradictions, or Within-Study vs Cross-Study
   hypothesis mislabeling.
5. Hallucinated PMIDs not present in the supplied CONTEXT.

Fail-open by design: any API/parse error or truncated rewrite preserves the
original draft report intact.
"""
from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field

logger = logging.getLogger(__name__)

_AUDITOR_SYSTEM_PROMPT = """You are a strict, independent Biomedical Scientific Auditor (Critic Agent).
Your ONLY job is to audit a draft biomedical report against the supplied CONTEXT and PMID study categories, and fix ONLY genuine scientific-rigor violations.

Audit checklist (5 rules):
1. **No Review-Only Causal Paths**: If a PMID is labeled `Review` in PMID_STUDY_TYPES, NEVER allow it to appear as a Layer 3 `Causal Path` — downgrade it to a `Review-reported summary` in Layer 1/2.
2. **Formulation & Background Separation**: Keep composite formulations (e.g., nanoparticles/combinations like RSV-SeNPs) distinct from single active ingredients (e.g., resveratrol), and keep unrelated-compound background studies separate from direct drug intervention claims.
3. **In silico vs. Wet-Lab / Clinical Separation**: Never merge computational / network pharmacology predictions (`In silico`) with wet-lab or clinical findings, and never frame an `In silico` prediction as contradicting an `In vivo` study.
4. **Epistemic Calibration & Layer Consistency**:
   - Replace uncalibrated superlatives ("strongest mechanism", "highest priority" without scope) with calibrated phrasing ("most directly relevant finding in the supplied evidence").
   - Replace uncalibrated decimal scores (e.g., 0.25 / 0.35) with concrete Evidence Status labels (`Within-Study Mediation Hypothesis`, `Cross-Model / Cross-Study Hypothesis`, `Direct Intervention Supported`, `Computational Prediction Only`).
   - Fix any Layer 2 vs. Layer 3 contradiction (do not say "no additional speculative paths" in Layer 2 if Layer 3 proposes an untested mediation hypothesis).
   - Distinguish `Within-Study Mediation Hypothesis` (parallel outcomes in one paper) from `Cross-Model / Cross-Study Hypothesis` (hops stitched across different studies).
5. **PMID Grounding**: Remove or correct any PMID that does NOT appear in ALLOWED_PMIDS. Keep all valid inline `[PMID:xxxxxxxx]` citations, all `[Q1: ...]` follow-up markers, and the exact response language ({LANGUAGE}).

Return ONLY a valid JSON object with this exact schema:
{
  "status": "PASS" | "REVISED",
  "issues": ["short description of each fixed issue (empty list if PASS)"],
  "revised_report": "full revised markdown report in {LANGUAGE} (omit or empty string if PASS)"
}
"""


@dataclass
class AuditResult:
    report: str
    passed: bool
    revised: bool
    issues: list[str] = field(default_factory=list)
    auditor_model: str = "unknown"


def _extract_json_object(raw: str) -> dict | None:
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text, flags=re.IGNORECASE)
        text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
        return obj if isinstance(obj, dict) else None
    except Exception:
        m = re.search(r"\{.*\}", text, flags=re.DOTALL)
        if not m:
            return None
        try:
            obj = json.loads(m.group(0))
            return obj if isinstance(obj, dict) else None
        except Exception:
            return None


def _format_audit_badge(result: AuditResult, language: str) -> str:
    model_lbl = result.auditor_model or "Verifier LLM"
    if language == "Traditional Chinese":
        if result.revised and result.issues:
            summary = "；".join(result.issues[:3])
            return f"\n\n---\n🛡️ **Critic Agent 科學稽核（{model_lbl}）**：已自動修訂 {len(result.issues)} 項細節（{summary}）"
        return f"\n\n---\n🛡️ **Critic Agent 科學稽核（{model_lbl}）**：通過 5 項科學嚴謹度檢查"
    if result.revised and result.issues:
        summary = "; ".join(result.issues[:3])
        return f"\n\n---\n🛡️ **Critic Agent Audit ({model_lbl})**: Refined {len(result.issues)} item(s) ({summary})"
    return f"\n\n---\n🛡️ **Critic Agent Audit ({model_lbl})**: Passed 5-point scientific rigor check"


class ScientificReportAuditor:
    """Second-pass Critic Agent using the configured Verifier LLM."""

    def __init__(self, llm_client):
        self.llm = llm_client

    def audit_and_refine(
        self,
        draft_report: str,
        user_question: str,
        allowed_pmids: list[str],
        pmid_study_categories: dict[str, str] | None = None,
        text_context: str = "",
        language: str = "English",
    ) -> AuditResult:
        model_label = f"{getattr(self.llm, 'provider', 'llm')}:{getattr(self.llm, 'model', 'unknown')}"
        if not draft_report or len(draft_report.strip()) < 120 or not self.llm:
            return AuditResult(report=draft_report, passed=True, revised=False, auditor_model=model_label)

        study_map = pmid_study_categories or {}
        pmid_lines = [
            f"- PMID:{p} ({study_map.get(str(p), 'Unspecified')})"
            for p in dict.fromkeys(str(x) for x in allowed_pmids)
        ]
        # Include up to 28,000 chars so all ~11 abstracts (Top-8 + 3 graph supplements)
        # remain visible to the auditor without false-positive truncation blind spots;
        # strip dense extracted-edge lists first if over budget.
        raw_ctx = text_context or ""
        if len(raw_ctx) > 28000:
            raw_ctx = re.sub(
                r"Structural Relationships \(Extracted\):(?:\n- [^\n]+)*",
                "",
                raw_ctx,
            )
        ctx_excerpt = raw_ctx[:28000]
        user_payload = (
            f"USER QUESTION:\n{user_question}\n\n"
            f"ALLOWED_PMIDS & PMID_STUDY_TYPES:\n" + ("\n".join(pmid_lines) or "(none)") + "\n\n"
            f"CONTEXT EXCERPT:\n{ctx_excerpt}\n\n"
            f"DRAFT REPORT TO AUDIT:\n{draft_report}"
        )
        system_msg = _AUDITOR_SYSTEM_PROMPT.replace("{LANGUAGE}", language or "English")
        messages = [
            {"role": "system", "content": system_msg},
            {"role": "user", "content": user_payload},
        ]

        model_name_raw = str(getattr(self.llm, "model", "") or "")
        model_name_low = model_name_raw.lower()
        try:
            from webapp.llm import is_reasoning_model_name

            is_reasoning = is_reasoning_model_name(model_name_raw) or (
                "gemini-2.5-pro" in model_name_low
            )
        except ImportError:
            is_reasoning = bool(
                re.match(r"(?:gpt-[5-9]|o[134](?:\b|-))", model_name_low)
                or any(
                    tok in model_name_low
                    for tok in (
                        "gpt-oss",
                        "reason",
                        "deepseek-r1",
                        "-r1",
                        "qwq",
                        "qwen3",
                        "thinking",
                        "magistral",
                        "gemini-2.5-pro",
                    )
                )
            )
        audit_max_tokens = 12000 if is_reasoning else 5500

        raw = None
        try:
            if hasattr(self.llm, "chat_completion_text"):
                raw = self.llm.chat_completion_text(
                    messages=messages,
                    temperature=0,
                    max_tokens=audit_max_tokens,
                    timeout=240.0,
                )
            elif hasattr(self.llm, "chat_completion"):
                raw = self.llm.chat_completion(
                    messages=messages, temperature=0, max_tokens=audit_max_tokens
                )
        except Exception as exc:
            logger.warning("ScientificReportAuditor call failed (fail-open): %s", exc)
            return AuditResult(report=draft_report, passed=True, revised=False, auditor_model=model_label)

        parsed = _extract_json_object(raw or "")
        if not parsed:
            logger.warning("ScientificReportAuditor returned non-JSON output (fail-open)")
            return AuditResult(report=draft_report, passed=True, revised=False, auditor_model=model_label)

        status = str(parsed.get("status") or "PASS").strip().upper()
        issues = [str(x).strip() for x in (parsed.get("issues") or []) if str(x).strip()]
        revised_text = str(parsed.get("revised_report") or "").strip()

        # Guard against empty, truncated, or ungrounded-PMID rewrites
        if status == "REVISED":
            if not revised_text or len(revised_text) < 0.4 * len(draft_report):
                logger.warning("ScientificReportAuditor REVISED output empty/truncated (fail-open without pass badge)")
                return AuditResult(
                    report=draft_report,
                    passed=False,
                    revised=False,
                    issues=[],
                    auditor_model=model_label,
                )
            if allowed_pmids:
                allowed_set = {str(p) for p in allowed_pmids}
                revised_pmids = set(
                    re.findall(r"(?i)PMID[:\s]\s*(\d{7,10})", revised_text)
                ) | set(re.findall(r"\[(\d{7,10})\]", revised_text))
                ungrounded = sorted(revised_pmids - allowed_set)
                if ungrounded:
                    logger.warning(
                        "ScientificReportAuditor REVISED output introduced ungrounded PMIDs %s (fail-open without pass badge)",
                        ungrounded,
                    )
                    return AuditResult(
                        report=draft_report,
                        passed=False,
                        revised=False,
                        issues=[],
                        auditor_model=model_label,
                    )
            res = AuditResult(
                report=revised_text,
                passed=False,
                revised=True,
                issues=issues,
                auditor_model=model_label,
            )
            res.report = revised_text + _format_audit_badge(res, language)
            return res

        res = AuditResult(
            report=draft_report,
            passed=True,
            revised=False,
            issues=[],
            auditor_model=model_label,
        )
        res.report = draft_report + _format_audit_badge(res, language)
        return res
