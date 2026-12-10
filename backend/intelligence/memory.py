"""
memory.py — Thread-safe conversation context and entity reference resolution.

Maintains a lightweight, dataset-versioned conversation memory supporting:
  - Entity & demographic follow-ups ("What about the girls?", "What about his marks?")
  - Ranking follow-ups ("Who is second?", "What about girls?", "Who is third?")
  - Cohort refinement follow-ups ("Which of them belong to the BC community?")
  - Evaluative/interpretive follow-ups anchored to verified structured analysis
  - Explicit-parameter precedence so stale context never overrides new queries
"""

from collections import deque
import re
import threading
from typing import Any

from .data_store import compute_dataset_version
from .schema import AcademicSchema


ORDINAL_WORDS = {
    "first": 1, "1st": 1,
    "second": 2, "2nd": 2,
    "third": 3, "3rd": 3,
    "fourth": 4, "4th": 4,
    "fifth": 5, "5th": 5,
    "sixth": 6, "6th": 6,
    "seventh": 7, "7th": 7,
    "eighth": 8, "8th": 8,
    "ninth": 9, "9th": 9,
    "tenth": 10, "10th": 10,
}


def parse_ordinal_token(text: str) -> int | None:
    """Extract an ordinal rank integer (1..50) from words or suffix numbers like 'second', '3rd'."""
    low = text.strip().lower()
    for word, val in ORDINAL_WORDS.items():
        if re.search(rf"\b{re.escape(word)}\b", low):
            return val
    m = re.search(r"\b(\d+)(?:st|nd|rd|th)\b", low)
    if m:
        val = int(m.group(1))
        if 1 <= val <= 50:
            return val
    return None


EVALUATIVE_FOLLOWUP_PATTERNS = [
    re.compile(r"\b(who|which\s+(?:group|cohort|subject|one|side))\s+(?:performed|did)\s+(?:well|better|best)\b", re.IGNORECASE),
    re.compile(r"\bperformed\s+(?:well|better)\b", re.IGNORECASE),
    re.compile(r"\bwho\s+won\b", re.IGNORECASE),
    re.compile(r"\b(?:what\s+does\s+(?:this|that)\s+mean|explain\s+(?:this|that|it)|summarize\s+(?:this|that|it)|give\s+(?:a\s+)?conclusion|why\s+is\s+(?:that|this))\b", re.IGNORECASE),
]

COHORT_REF_PATTERN = re.compile(
    r"\b(?:of\s+them|among\s+them|from\s+them|out\s+of\s+them|among\s+those|of\s+those|those\s+students)\b",
    re.IGNORECASE,
)


class ConversationMemory:
    """
    Thread-safe conversation state storing compact chat history, active entity slots,
    and the latest structured analytical result bound to a dataset version.
    """

    def __init__(self, max_history: int = 4):
        self.max_history = max_history
        self._lock = threading.RLock()
        self.history: deque[dict[str, str]] = deque(maxlen=max_history)
        self.dataset_version: str | None = None
        self.last_query_type: str | None = None
        self.last_subject_code: str | None = None
        self.last_student_name: str | None = None
        self.last_student_reg: str | None = None
        self.last_gender: str | None = None
        self.last_community: str | None = None
        self.last_rank: int | None = None
        self.last_order_dir: str = "desc"
        self.last_analysis: dict[str, Any] | None = None

    def sync_dataset_version(self, version: str) -> bool:
        """
        Bind memory to the active dataset version.
        Clears stale history, entity slots, and last_analysis if the dataset changed.
        """
        with self._lock:
            if self.dataset_version is not None and self.dataset_version != version:
                self.clear()
                self.dataset_version = version
                return True

            if self.dataset_version is None:
                self.dataset_version = version
            return False

    def has_valid_analysis(self, dataset_version: str | None = None) -> bool:
        """Return True if structured last_analysis exists and matches the active dataset version."""
        with self._lock:
            if not self.last_analysis:
                return False
            target_version = dataset_version or self.dataset_version
            if not target_version:
                return False
            return self.last_analysis.get("dataset_version") == target_version

    @staticmethod
    def is_evaluative_follow_up(query: str) -> bool:
        """Detect evaluative or interpretive follow-up phrasing."""
        q = query.strip()
        return any(pat.search(q) for pat in EVALUATIVE_FOLLOWUP_PATTERNS)

    def record_turn(
        self,
        user_query: str,
        assistant_response: str,
        query_type: str | None = None,
        subject_code: str | None = None,
        student_name: str | None = None,
        student_reg: str | None = None,
        gender: str | None = None,
        community: str | None = None,
        rank: int | None = None,
        order_dir: str | None = None,
        clear_demographics: bool = False,
        analysis: dict[str, Any] | None = None,
    ):
        """Record an interaction turn and update context references and structured analysis."""
        with self._lock:
            self.history.append({"role": "user", "content": user_query})
            self.history.append({"role": "assistant", "content": assistant_response})

            if clear_demographics:
                self.last_gender = None
                self.last_community = None
            if query_type:
                self.last_query_type = query_type
            if subject_code is not None:
                self.last_subject_code = subject_code
            elif query_type in ("topper", "ranking", "student_ranking") and "subject" not in user_query.lower():
                # Clear subject slot when a fresh class-wide ranking runs
                self.last_subject_code = None
            if student_name:
                self.last_student_name = student_name
            if student_reg:
                self.last_student_reg = student_reg
            if gender:
                self.last_gender = gender
            if community:
                self.last_community = community
            if rank is not None:
                self.last_rank = rank
            if order_dir:
                self.last_order_dir = order_dir
            if analysis is not None:
                self.last_analysis = analysis

    def resolve_follow_up(self, query: str, schema: AcademicSchema) -> tuple[str, dict[str, Any]]:
        """
        Detects follow-up, ranking-continuation, cohort-refinement, or pronoun queries
        without allowing stale context to override explicit parameters in the new query.
        """
        with self._lock:
            q_lower = query.strip().lower()
            hints: dict[str, Any] = {}

            female_pattern = bool(re.search(r"\b(girls|female|women|girl)\b", q_lower))
            male_pattern = bool(re.search(r"\b(boys|male|men|boy)\b", q_lower))
            explicit_class_scope = bool(
                re.search(r"\b(class|overall|all\s+students|everyone|entire\s+batch)\b", q_lower)
            )

            # 0. Cohort refinement ("Which of them belong to BC?", "How many of them are girls?")
            if self.has_valid_analysis() and COHORT_REF_PATTERN.search(q_lower):
                prior_plan = self.last_analysis.get("plan")
                if prior_plan and prior_plan.operation in (
                    "conditional", "ranking", "retrieval", "arrear_ranking", "absentee_analysis"
                ):
                    hints["cohort_refinement"] = True
                    hints["inherited_intent"] = self.last_analysis.get("intent")
                    if female_pattern and not male_pattern:
                        hints["gender"] = "Female"
                    elif male_pattern and not female_pattern:
                        hints["gender"] = "Male"
                    for comm in schema.available_communities:
                        if re.search(rf"\b{re.escape(comm.lower())}\b", q_lower):
                            hints["community"] = comm
                            break
                    return query, hints

            # 1. Comparison check: "Compare boys and girls", "Compare their marks", etc.
            is_comparison = bool(re.search(r"\b(compare|comparison|difference|vs|versus|between)\b", q_lower))
            if is_comparison:
                if (female_pattern and male_pattern) or any(k in q_lower for k in ["both", "their", "gender"]):
                    return "Compare male vs female performance", {"compare_target": "gender"}
                return query, hints

            # 2. Single Gender follow-up ("What about the girls?", "and boys?", "female students?")
            if (female_pattern ^ male_pattern) and (
                "what about" in q_lower or "how about" in q_lower or q_lower.startswith("and ") or len(q_lower.split()) <= 4
            ):
                target_gender = "Female" if female_pattern else "Male"
                hints["gender"] = target_gender
                if self.last_query_type == "pass_percentage":
                    return f"What is the pass percentage for {target_gender.lower()} students?", hints
                if self.last_query_type == "failed_list":
                    return f"Which {target_gender.lower()} students failed in subjects?", hints
                if self.last_query_type in ("ranking", "topper", "student_ranking"):
                    inherited_rank = self.last_rank or 1
                    hints["rank"] = inherited_rank
                    hints["ranking_follow_up"] = True
                    hints["order_dir"] = self.last_order_dir
                    if inherited_rank == 1:
                        return f"Who is the {target_gender.lower()} class topper?", hints
                    return f"Rank {inherited_rank} {target_gender.lower()} student", hints
                return f"Who is the {target_gender.lower()} class topper?", hints

            # 3. Short ordinal ranking follow-up ("Who is second?", "Who is third?", "And 4th?")
            ord_rank = parse_ordinal_token(q_lower)
            if ord_rank is None:
                m_rank_num = re.search(r"\brank\s*(\d+)\b", q_lower)
                if m_rank_num:
                    ord_rank = int(m_rank_num.group(1))
            if (
                ord_rank is not None
                and self.last_query_type in ("ranking", "topper", "student_ranking")
                and len(q_lower.split()) <= 6
                and not schema.resolve_subject(q_lower)
                and not re.search(r"\b(community|backlog|backlogs|arrear|arrears|semester|sem)\b", q_lower)
            ):
                hints["ranking_follow_up"] = True
                hints["rank"] = ord_rank
                hints["order_dir"] = self.last_order_dir
                if not explicit_class_scope and not (female_pattern or male_pattern):
                    if self.last_gender:
                        hints["gender"] = self.last_gender
                    if self.last_community:
                        hints["community"] = self.last_community
                if self.last_subject_code and not explicit_class_scope:
                    hints["subject_code"] = self.last_subject_code
                return query, hints

            # 4. Subject reference ("Who topped in it?", "What is its pass percentage?", "Average in it")
            if re.search(r"\b(in it|for it|in that subject|for that course)\b", q_lower):
                if self.last_subject_code:
                    resolved = q_lower.replace("in it", f"in {self.last_subject_code}").replace("for it", f"for {self.last_subject_code}")
                    hints["subject_code"] = self.last_subject_code
                    return resolved, hints

            # 5. Student pronoun reference ("What about his marks?", "Her rank?", "How did he perform?")
            if re.search(r"\b(his|her|he|she|him)\b", q_lower):
                if self.last_student_reg or self.last_student_name:
                    ident = self.last_student_reg or self.last_student_name
                    resolved = f"{query} for student {ident}"
                    hints["student_reg"] = self.last_student_reg
                    hints["student_name"] = self.last_student_name
                    return resolved, hints

            # 6. Comparison follow-up ("Compare their marks", "Compare both", "Compare them")
            if any(k in q_lower for k in ["compare their", "compare them", "compare both"]):
                if self.last_gender or (self.last_analysis and self.last_analysis.get("query_type") == "gender_comparison"):
                    hints["compare_target"] = "gender"
                    return "Compare male vs female performance", hints

            # 7. Evaluative / interpretive follow-up anchored to valid structured analysis
            if self.has_valid_analysis() and self.is_evaluative_follow_up(q_lower):
                hints["evaluative_follow_up"] = True
                hints["inherited_intent"] = self.last_analysis.get("intent")
                return query, hints

            return query, hints

    def get_compact_history(self) -> list[dict[str, str]]:
        """Return a lightweight history for LLM context without bloating tokens."""
        with self._lock:
            return list(self.history)

    def clear(self):
        """Reset conversation state when a new dataset is uploaded or session resets."""
        with self._lock:
            self.history.clear()
            self.dataset_version = None
            self.last_query_type = None
            self.last_subject_code = None
            self.last_student_name = None
            self.last_student_reg = None
            self.last_gender = None
            self.last_community = None
            self.last_rank = None
            self.last_order_dir = "desc"
            self.last_analysis = None
