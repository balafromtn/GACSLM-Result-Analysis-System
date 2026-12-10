"""
context_builder.py — Compact, budgeted verified context builder for Path B LLM calls.

Ensures the LLM NEVER receives the full raw dataset — only verified analytical facts,
methodology notes, applied filter scope, and strict character/fact limits.
"""

from typing import Any
import re
from .schema import AcademicSchema


def _collect_verified_numbers(query_result: Any, store: Any) -> tuple[set[float], set[float]]:
    """
    Collect all verified numbers and verified percentages from Python execution results.
    Returns (verified_numbers, verified_percentages).
    """
    sources = list(getattr(query_result, "verified_facts", []) or [])
    summary = getattr(query_result, "summary_markdown", "") or ""
    if summary:
        sources.append(summary)
    combined = "\n".join(sources)

    # Strip register numbers and course codes before extracting numeric claims
    stripped = re.sub(r"\b\d{2}[A-Za-z]{2,5}\d{3,8}\b", " ", combined)
    stripped = re.sub(r"\b2\d[A-Z]{2,5}\d{0,4}[A-Z0-9]*\b", " ", stripped)

    verified_pcts: set[float] = set()
    for m in re.finditer(r"(\d+(?:\.\d+)?)\s*%", stripped):
        verified_pcts.add(round(float(m.group(1)), 2))

    verified_nums: set[float] = {float(len(getattr(store, "students", [])))}
    for m in re.finditer(r"\b(\d+(?:\.\d+)?)\b", stripped):
        verified_nums.add(round(float(m.group(1)), 2))

    # Allow 1..10 list item ordinals and exact pairwise differences of verified numbers
    for i in range(1, 11):
        verified_nums.add(float(i))
    base_list = sorted(verified_nums)
    if len(base_list) <= 40:
        for i, a in enumerate(base_list):
            for b in base_list[i:]:
                verified_nums.add(round(b - a, 2))
                verified_nums.add(round(a + b, 2))

    return verified_nums, verified_pcts


def verify_llm_response(response_text: str, query_result: Any, store: Any) -> tuple[bool, str]:
    """
    Validate LLM-generated prose against verified Python execution results.
    Detects fabricated register numbers, unknown subject codes, invented/swapped student
    names, altered marks/ranks, unsupported percentages, and unsupported community claims.
    Returns: (is_valid, reason)
    """
    if not response_text or not response_text.strip():
        return False, "Empty LLM response"

    data = getattr(query_result, "data", None)
    facts_blob = "\n".join(getattr(query_result, "verified_facts", []) or [])
    summary_blob = getattr(query_result, "summary_markdown", "") or ""
    grounding_blob = f"{facts_blob}\n{summary_blob}".lower()

    # 1. Check register numbers mentioned exist in the active dataset and retrieved scope
    cited_regs = re.findall(r"\b\d{2}[A-Za-z]{2,5}\d{3,8}\b", response_text)
    for reg in cited_regs:
        if reg.lower() not in store.reg_index:
            return False, f"Fabricated or unknown register number '{reg}' cited by LLM."

    if isinstance(data, dict) and "register_no" in data and "name" in data:
        expected_reg = str(data["register_no"]).lower()
        for reg in cited_regs:
            if reg.lower() != expected_reg:
                return False, f"LLM cited register number '{reg}' instead of verified '{data['register_no']}'."
        if str(data["name"]).lower() not in response_text.lower() and expected_reg not in response_text.lower():
            return False, f"LLM omitted verified student '{data['name']}'."

    # 2. Check subject codes cited match known dataset subject codes
    cited_codes = re.findall(r"\b2\d[A-Z]{3,5}\d{0,3}[A-Z0-9]?\b", response_text)
    for code in cited_codes:
        if code not in store.subject_stats:
            return False, f"Unknown subject code '{code}' cited by LLM."

    # 3. Check student names: detect known out-of-scope students or bolded fabricated names
    allowed_names: set[str] = set()
    if isinstance(data, dict) and "name" in data:
        allowed_names.add(str(data["name"]).lower())
    elif isinstance(data, list):
        for item in data:
            if isinstance(item, dict) and "name" in item:
                allowed_names.add(str(item["name"]).lower())

    resp_lower = response_text.lower()
    for known_name in store.name_index.keys():
        if len(known_name) > 3 and re.search(rf"\b{re.escape(known_name)}\b", resp_lower):
            if known_name not in grounding_blob and (not allowed_names or known_name not in allowed_names):
                return False, f"Out-of-scope student '{known_name}' cited by LLM."

    # Also catch invented student names formatted in bold or preceding a register number when single/list student facts exist
    if query_result.operation in ("ranking", "retrieval", "conditional", "arrear_ranking") and allowed_names:
        for bold_tok in re.findall(r"\*\*([A-Z][A-Z\s\.]{2,30})\*\*", response_text):
            cand = bold_tok.strip().lower()
            if cand not in allowed_names and cand not in grounding_blob and not any(cand in n for n in allowed_names):
                if cand not in {"male", "female", "pass", "fail", "ra", "absent", "bc", "mbc", "sc", "st", "oc"}:
                    return False, f"Unsupported bold student/entity '{bold_tok.strip()}' cited by LLM."

    # 4. Check percentages, ranks, and numeric marks against verified facts
    verified_nums, verified_pcts = _collect_verified_numbers(query_result, store)

    cleaned_resp = re.sub(r"\b\d{2}[A-Za-z]{2,5}\d{3,8}\b", " ", response_text)
    cleaned_resp = re.sub(r"\b2\d[A-Z]{2,5}\d{0,4}[A-Z0-9]*\b", " ", cleaned_resp)

    for pct_m in re.finditer(r"(\d+(?:\.\d+)?)\s*%", cleaned_resp):
        pct_val = round(float(pct_m.group(1)), 2)
        if not any(abs(pct_val - vp) <= 0.1 for vp in verified_pcts):
            return False, f"Unsupported percentage '{pct_val}%' cited by LLM."

    for rank_m in re.finditer(r"\b[Rr]ank\s*#?\s*(\d+)\b", cleaned_resp):
        r_num = int(rank_m.group(1))
        if f"rank {r_num}" not in grounding_blob and f"rank: {r_num}" not in grounding_blob and f"rank **{r_num}**" not in grounding_blob:
            if float(r_num) not in verified_nums:
                return False, f"Unsupported rank 'Rank {r_num}' cited by LLM."

    for num_m in re.finditer(r"\b(\d+(?:\.\d+)?)\b", cleaned_resp):
        val = round(float(num_m.group(1)), 2)
        if 2020 <= val <= 2035:
            continue  # Ignore exam session years like 2026
        if val >= 11 or "." in num_m.group(1):
            if not any(abs(val - vn) <= 0.1 for vn in verified_nums):
                return False, f"Unsupported numerical claim '{num_m.group(1)}' cited by LLM."

    # 5. Reject unsupported community claims when result is not community-scoped
    if query_result.operation not in ("community_analysis", "group_by", "retrieval", "conditional", "ranking", "arrear_ranking"):
        for comm in getattr(store.schema, "available_communities", set()):
            if re.search(rf"\b{re.escape(comm.lower())}\b", resp_lower) and comm.lower() not in grounding_blob:
                return False, f"Unsupported community '{comm}' claim cited by LLM."

    return True, "Verified"


class ContextBuilder:
    """Builds compact, strictly bounded LLM prompts from verified Python query results."""

    def __init__(self, max_facts: int = 18, max_chars: int = 2400):
        self.max_facts = max_facts
        self.max_chars = max_chars

    def build_verified_context(
        self,
        query_result: Any,
        schema: AcademicSchema,
        filters_applied: list[dict[str, Any]] | None = None,
        methodology: str | None = None,
    ) -> str:
        """
        Format verified facts, scope metadata, and methodology within configurable limits.
        """
        lines = [
            f"DATASET SCOPE: {schema.degree_branch} | {schema.exam_month_year} | "
            f"Current Sem: {schema.current_semester_str or 'N/A'} | Total Students: {schema.student_count}"
        ]

        if filters_applied:
            filter_str = ", ".join(
                f"{f.get('field')} {f.get('op')} {f.get('val')}"
                for f in filters_applied
            )
            lines.append(f"APPLIED FILTERS: {filter_str}")

        if methodology:
            lines.append(f"METHODOLOGY: {methodology}")

        lines.append("VERIFIED FACTS (Single Source of Truth):")

        char_count = sum(len(line) + 1 for line in lines)
        facts = list(getattr(query_result, "verified_facts", []) or [])
        included = 0

        for fact in facts[: self.max_facts]:
            entry = f"- {fact}"
            if char_count + len(entry) + 1 > self.max_chars:
                break
            lines.append(entry)
            char_count += len(entry) + 1
            included += 1

        remaining = len(facts) - included
        if remaining > 0:
            note = f"- [... {remaining} additional verified record(s) truncated by context budget]"
            if char_count + len(note) + 1 <= self.max_chars + 120:
                lines.append(note)

        return "\n".join(lines)

    @staticmethod
    def build_planner_schema_summary(schema: AcademicSchema) -> str:
        """Compact schema description for fallback LLM structured query planning."""
        core = ", ".join(f"{c} ({t})" for c, t in list(schema.core_subjects.items())[:12])
        arrear = ", ".join(f"{c} ({t})" for c, t in list(schema.arrear_subjects.items())[:8])
        genders = ", ".join(sorted(schema.available_genders)) or "Male, Female"
        communities = ", ".join(sorted(schema.available_communities)) or "None"
        sems = ", ".join(schema.semester_labels[k] for k in sorted(schema.semester_labels)) or schema.current_semester_str
        return (
            f"Semesters: [{sems}] (Current: {schema.current_semester_str})\n"
            f"Genders: [{genders}]\n"
            f"Communities: [{communities}]\n"
            f"Core Subjects: {core}\n"
            f"Arrear Subjects: {arrear or 'None'}"
        )
