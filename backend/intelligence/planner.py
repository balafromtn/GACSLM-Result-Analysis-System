"""
planner.py — Schema-aware Query Planner, Intent Classifier, and Safe LLM Plan Parser.

Maps natural language questions to typed, validated QueryPlan instances using:
  1. Deterministic parameter & intent extraction (ranking, filters, community, backlog, stats).
  2. Bounded contextual resolution with dataset-versioned ConversationMemory.
  3. Clarification detection for vague queries & optional LLM JSON QueryPlan extraction
     for complex multi-condition questions (validated before execution).
"""

from dataclasses import replace
import json
import re
from typing import Any

from .context_builder import ContextBuilder
from .engine import AggregationSpec, FilterCondition, QueryPlan
from .memory import ConversationMemory, parse_ordinal_token
from .schema import AcademicSchema, int_to_roman


class QueryPlanner:
    """Plans academic analysis queries into safe, structured QueryPlans."""

    WORD_TO_NUM = {
        "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
        "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
    }

    AMBIGUOUS_PHRASES = {
        "help", "hi", "hello", "show", "details", "info", "marks", "result",
        "results", "tell me", "what about marks", "show them", "check",
    }

    @staticmethod
    def _extract_demographic_filters(
        q_lower: str,
        schema: AcademicSchema,
        hints: dict[str, Any] | None = None,
    ) -> list[FilterCondition]:
        """Extract validated gender and community filters from query text and memory hints."""
        hints = hints or {}
        filters: list[FilterCondition] = []

        if re.search(r"\b(female|girls|girl|women)\b", q_lower) or hints.get("gender") == "Female":
            filters.append(FilterCondition(field="gender", op="==", val="Female"))
        elif re.search(r"\b(male|boys|boy|men)\b", q_lower) or hints.get("gender") == "Male":
            filters.append(FilterCondition(field="gender", op="==", val="Male"))

        hint_comm = hints.get("community")
        if hint_comm:
            filters.append(FilterCondition(field="community", op="==", val=hint_comm))
        else:
            for comm in sorted(schema.available_communities, key=len, reverse=True):
                if re.search(rf"\b{re.escape(comm.lower())}\b", q_lower):
                    filters.append(FilterCondition(field="community", op="==", val=comm))
                    break

        return filters

    @staticmethod
    def _extract_semesters(q_lower: str, schema: AcademicSchema) -> list[str]:
        """Extract all mentioned semester Roman labels from query text."""
        sems: list[str] = []
        for m in re.finditer(
            r"\b(?:semester|sem)\s*[-:]?\s*(\d+|i{1,3}v?|v|vi{0,3}|ix|x)\b", q_lower
        ):
            tok = m.group(1).strip()
            if tok.isdigit():
                sem_int = int(tok)
                label = schema.semester_labels.get(sem_int, int_to_roman(sem_int))
            else:
                label = tok.upper()
            if label not in sems:
                sems.append(label)
        return sems

    @staticmethod
    def _merge_filters(
        base_filters: list[FilterCondition],
        extra_filters: list[FilterCondition],
    ) -> list[FilterCondition]:
        merged = list(base_filters)
        for ef in extra_filters:
            replaced = False
            for idx, bf in enumerate(merged):
                if bf.field == ef.field and bf.op == ef.op:
                    merged[idx] = ef
                    replaced = True
                    break
            if not replaced:
                merged.append(ef)
        return merged

    @staticmethod
    def _build_ranking_plan(
        filters: list[FilterCondition],
        target_rank: int | None,
        order_dir: str,
        limit: int,
        ranking_policy: str,
        subject_code: str | None,
        query_string: str,
    ) -> QueryPlan:
        metric = f"marks.{subject_code}" if subject_code else "total_marks"
        return QueryPlan(
            operation="ranking",
            target="subject" if subject_code else "student",
            filters=filters,
            order_by="total",
            order_dir=order_dir,
            limit=limit,
            target_rank=target_rank,
            ranking_policy=ranking_policy,
            subject_code=subject_code,
            meta={
                "topper_only": (target_rank == 1 and order_dir == "desc"),
                "query_string": query_string,
                "extracted_params": {
                    "intent": "student_ranking",
                    "filters": {f.field: f.val for f in filters},
                    "rank": target_rank,
                    "sort": "ascending" if order_dir == "asc" else "descending",
                    "metric": metric,
                    "ranking_policy": ranking_policy,
                },
            },
        )

    def plan_query(
        self,
        query: str,
        schema: AcademicSchema,
        memory: ConversationMemory | None = None,
    ) -> tuple[QueryPlan, bool, str]:
        """
        Parses a query into (QueryPlan, is_direct_path, intent_name).
        `intent_name == "needs_llm_plan"` signals Dispatcher to try structured JSON planning.
        `intent_name == "clarification"` signals Dispatcher to ask for clarification.
        """
        resolved_query = query
        hints: dict[str, Any] = {}
        if memory:
            resolved_query, hints = memory.resolve_follow_up(query, schema)

        q_lower = resolved_query.strip().lower()

        requires_llm = any(k in q_lower for k in [
            "recommend", "suggestion", "improve", "advice", "pedagogical",
            "why", "how to help", "weakness", "observation", "insight", "analyze and suggest",
        ])

        demog_filters = self._extract_demographic_filters(q_lower, schema, hints)
        sems_found = self._extract_semesters(q_lower, schema)
        single_sem_filter = (
            [FilterCondition(field="semester", op="==", val=sems_found[0])]
            if len(sems_found) == 1
            else []
        )

        # ── Follow-up A: Cohort Refinement ("Which of them belong to BC?") ──
        if hints.get("cohort_refinement") and memory and memory.has_valid_analysis():
            prior_plan: QueryPlan = memory.last_analysis["plan"]
            extra_filters = list(demog_filters)
            if "passed" in q_lower or "pass" in q_lower:
                extra_filters.append(FilterCondition(field="all_core_passed", op="==", val=True))
            refined_filters = self._merge_filters(prior_plan.filters, extra_filters)
            inherited_intent = hints.get("inherited_intent") or memory.last_analysis.get("intent", "conditional")
            refined_plan = replace(
                prior_plan,
                filters=refined_filters,
                meta={
                    **(prior_plan.meta or {}),
                    "original_query": query,
                    "cohort_refined_from": inherited_intent,
                },
            )
            return refined_plan, not requires_llm, f"{inherited_intent}_refined"

        # ── Follow-up B: Student Pronoun Follow-up ─────────────────────────
        if hints.get("student_reg") or hints.get("student_name"):
            search_val = hints.get("student_reg") or hints.get("student_name")
            filters = (
                [FilterCondition(field="register_no", op="==", val=hints["student_reg"])]
                if hints.get("student_reg")
                else []
            )
            plan = QueryPlan(
                operation="retrieval",
                target="student",
                filters=filters,
                meta={"query_string": search_val, "original_query": query},
            )
            return plan, not requires_llm, "student_lookup"

        # ── Follow-up C: Ranking Follow-up ("Who is second?", "What about girls?", "Who is third?") ──
        if hints.get("ranking_follow_up"):
            target_rank = hints.get("rank") or 1
            subj_code = hints.get("subject_code") or schema.resolve_subject(q_lower)
            order_dir = hints.get("order_dir", "desc")
            policy = "competition" if "competition" in q_lower else ("positional" if "positional" in q_lower else "dense")
            if target_rank == 1 and "dense" not in q_lower and order_dir == "desc":
                policy = "competition"
            plan = self._build_ranking_plan(
                filters=demog_filters + single_sem_filter,
                target_rank=target_rank,
                order_dir=order_dir,
                limit=1,
                ranking_policy=policy,
                subject_code=subj_code,
                query_string=resolved_query,
            )
            return plan, not requires_llm, "student_ranking"

        # ── Intent 0: Clarification check for ultra-vague or genuinely ambiguous inputs ──
        stripped_punct = re.sub(r"[^a-z0-9\s]", "", q_lower).strip()
        if not stripped_punct or stripped_punct in self.AMBIGUOUS_PHRASES:
            plan = QueryPlan(
                operation="aggregation",
                target="class",
                meta={"clarification_needed": True, "original_query": query},
            )
            return plan, True, "clarification"

        # Ambiguous community lowest-mark phrasing (e.g. "Which community guys had lowest mark?")
        has_comm_word = bool(re.search(r"\b(community|communities|caste)\b", q_lower))
        specific_comm = any(f.field == "community" for f in demog_filters)
        if (
            has_comm_word
            and not specific_comm
            and re.search(r"\b(lowest|minimum|min)\b", q_lower)
            and not re.search(r"\b(average|avg|mean|each\s+community|per\s+community|by\s+community|wise|performance|performing|overall\s+student|backlog|backlogs|arrear|arrears)\b", q_lower)
        ):
            clar_q = (
                "Your question about **lowest marks by community** can mean a few different analyses. "
                "Please clarify which one you need:\n\n"
                "1. **Lowest-scoring student overall** in the class (with their community)\n"
                "2. **Lowest-scoring student in each community** (minimum mark per community)\n"
                "3. **Community with the lowest average marks**\n"
                "4. **Lowest-scoring male student by community**"
            )
            plan = QueryPlan(
                operation="aggregation",
                target="community",
                meta={"clarification_needed": True, "clarification_question": clar_q, "original_query": query},
            )
            return plan, True, "clarification"

        # Ambiguous unscoped ordinal rank on cold turn (e.g. "Who is the second highest?" with no scope/context)
        has_explicit_scope = bool(
            demog_filters
            or single_sem_filter
            or schema.resolve_subject(q_lower)
            or re.search(r"\b(class|overall|batch|all\s+students|everyone|topper)\b", q_lower)
        )
        ord_check = parse_ordinal_token(q_lower)
        if (
            ord_check is not None
            and not has_explicit_scope
            and not hints.get("ranking_follow_up")
            and not re.search(r"\b(top|bottom|lowest|highest)\s+\d+", q_lower)
        ):
            clar_q = (
                f"Which scope should I use for **Rank {ord_check}**?\n\n"
                "* Overall **class** (e.g., *\"Who is the second highest of the class?\"*)\n"
                "* **Female** or **Male** students (e.g., *\"Second highest mark scored girl?\"*)\n"
                "* A specific **community**, **semester**, or **subject**"
            )
            plan = QueryPlan(
                operation="ranking",
                target="class",
                meta={"clarification_needed": True, "clarification_question": clar_q, "original_query": query},
            )
            return plan, True, "clarification"

        # ── Intent 1: Community Performance & Failure Analysis ─────────────
        if has_comm_word and not specific_comm and re.search(
            r"\b(lowest|highest|best|worst|perform\w*|average|avg|minimum|min|fail\w*|backlog\w*|compare|comparison|wise|across|rank\w*|stats|summary|analysis)\b",
            q_lower,
        ):
            asc = bool(re.search(r"\b(lowest|worst|bottom|weakest|poor|minimum|min)\b", q_lower))
            if re.search(r"\b(fail\w*|backlog\w*|arrear\w*)\b", q_lower):
                focus = "failure"
            elif re.search(r"\b(minimum|min|lowest\s+mark|lowest\s+marks|lowest-scoring\s+student|lowest\s+scoring)\b", q_lower) and not re.search(r"\b(average|avg|mean|performance|performing)\b", q_lower):
                focus = "minimum"
            else:
                focus = "average"
            is_compare_style = bool(re.search(r"\b(compare|comparison|wise|across)\b", q_lower)) and not asc and focus == "average"
            plan = QueryPlan(
                operation="community_analysis",
                target="community",
                filters=[f for f in demog_filters if f.field != "community"] + single_sem_filter,
                order_dir="asc" if asc else "desc",
                meta={"query_string": resolved_query, "focus": focus},
            )
            intent_name = "community_comparison" if is_compare_style else "community_analysis"
            return plan, not requires_llm, intent_name

        # ── Intent 2: Subject Failure / Pass Rate Ranking ──────────────────
        if re.search(r"\b(subject|subjects|course|courses|paper|papers)\b", q_lower) and any(
            k in q_lower
            for k in [
                "highest fail", "highest failure", "most fail", "worst", "lowest pass",
                "toughest", "hardest", "highest pass", "best pass", "easiest",
            ]
        ):
            if any(k in q_lower for k in ["highest pass", "best pass", "easiest"]):
                order_by, order_dir = "pass_percentage", "desc"
            elif "lowest pass" in q_lower:
                order_by, order_dir = "pass_percentage", "asc"
            else:
                order_by, order_dir = "fail_percentage", "desc"
            plan = QueryPlan(
                operation="subject_ranking",
                target="subject",
                order_by=order_by,
                order_dir=order_dir,
                limit=10,
                meta={"query_string": resolved_query},
            )
            return plan, not requires_llm, "subject_ranking"

        # ── Intent 3: Backlog / Arrear Extremum Ranking (Min & Most) ───────
        has_backlog_word = bool(re.search(r"\b(backlog|backlogs|arrear|arrears)\b", q_lower))
        if has_backlog_word and re.search(r"\b(lowest|minimum|min|fewest|least|zero|0)\b", q_lower):
            include_zero = bool(re.search(r"\b(zero|0|including\s+zero|with\s+no\s+backlogs?|without\s+backlogs?)\b", q_lower))
            plan = QueryPlan(
                operation="arrear_ranking",
                target="student",
                filters=demog_filters + single_sem_filter,
                order_dir="asc",
                limit=25,
                meta={"query_string": resolved_query, "extremum": "min", "include_zero_backlogs": include_zero},
            )
            return plan, not requires_llm, "arrear_ranking"

        if any(k in q_lower for k in ["most arrear", "highest arrear", "maximum arrear", "most backlog", "most fail"]):
            plan = QueryPlan(
                operation="arrear_ranking",
                target="student",
                filters=demog_filters + single_sem_filter,
                order_dir="desc",
                limit=15,
                meta={"query_string": resolved_query},
            )
            return plan, not requires_llm, "arrear_ranking"

        # ── Intent 4: Student Ranking (Topper, Rank N, N-th Highest/Lowest, Top N) ──
        ord_rank = parse_ordinal_token(q_lower)
        rank_num_match = re.search(r"\brank\s*(\d+)\b", q_lower)
        explicit_rank_num = int(rank_num_match.group(1)) if rank_num_match else None

        is_topper_phrase = any(
            k in q_lower for k in ["topper", "first rank", "highest mark", "highest score", "highest scoring", "highest-scoring", "top scorer", "second highest", "third highest"]
        ) or bool(re.search(r"\b(?:second|2nd|third|3rd|fourth|4th|fifth|5th|\d+(?:st|nd|rd|th))\s+(?:highest|top|best|scorer|girl|boy|student|performer|class\s+topper)", q_lower))

        is_lowest_student = (
            bool(re.search(r"\b(lowest|minimum|least)\b", q_lower))
            and (
                bool(re.search(r"\b(student|scorer|scoring|score|mark|marks|performer|girl|boy|class)\b", q_lower))
                or bool(demog_filters)
            )
            and not has_backlog_word
            and not has_comm_word
            and not re.search(r"\b(pass\s+rate|pass\s+percentage|subject)\b", q_lower)
        )

        top_n_match = re.search(r"\b(top|best)\s*(\d+|one|two|three|four|five|ten)\b", q_lower)
        bottom_n_match = re.search(r"\b(bottom|last|lowest)\s*(\d+|one|two|three|four|five|ten)\b", q_lower)

        if is_topper_phrase or is_lowest_student or explicit_rank_num is not None or top_n_match or bottom_n_match or re.search(r"\b(rank|leaderboard)\b", q_lower):
            subj_code = schema.resolve_subject(q_lower)
            combined_filters = demog_filters + single_sem_filter

            if is_lowest_student and not bottom_n_match:
                target_rank = ord_rank or explicit_rank_num or 1
                plan = self._build_ranking_plan(
                    filters=combined_filters,
                    target_rank=target_rank,
                    order_dir="asc",
                    limit=1,
                    ranking_policy="dense",
                    subject_code=subj_code,
                    query_string=resolved_query,
                )
                return plan, not requires_llm, "student_ranking"

            # Specific rank requested via ordinal ("second highest", "third topper") or "rank N"
            if (ord_rank is not None and not top_n_match and not bottom_n_match) or explicit_rank_num is not None:
                target_rank = explicit_rank_num if explicit_rank_num is not None else ord_rank
                if "competition" in q_lower:
                    policy = "competition"
                elif "positional" in q_lower:
                    policy = "positional"
                elif target_rank == 1 and "dense" not in q_lower and explicit_rank_num != 1 and not is_lowest_student:
                    policy = "competition"
                else:
                    policy = "dense"
                plan = self._build_ranking_plan(
                    filters=combined_filters,
                    target_rank=target_rank,
                    order_dir="desc",
                    limit=1,
                    ranking_policy=policy,
                    subject_code=subj_code,
                    query_string=resolved_query,
                )
                intent_label = "topper" if (target_rank == 1 and policy == "competition") else "student_ranking"
                return plan, not requires_llm, intent_label

            # Standard Rank 1 Topper
            if is_topper_phrase and not top_n_match:
                plan = self._build_ranking_plan(
                    filters=combined_filters,
                    target_rank=1,
                    order_dir="desc",
                    limit=1,
                    ranking_policy="competition",
                    subject_code=subj_code,
                    query_string=resolved_query,
                )
                return plan, not requires_llm, "topper"

            # Top N or Bottom N
            reverse = True
            n_val = 5
            if top_n_match:
                raw_n = top_n_match.group(2)
                n_val = self.WORD_TO_NUM.get(raw_n, int(raw_n) if raw_n.isdigit() else 5)
            elif bottom_n_match:
                raw_n = bottom_n_match.group(2)
                n_val = self.WORD_TO_NUM.get(raw_n, int(raw_n) if raw_n.isdigit() else 5)
                reverse = False

            plan = self._build_ranking_plan(
                filters=combined_filters,
                target_rank=None,
                order_dir="desc" if reverse else "asc",
                limit=min(n_val, 25),
                ranking_policy="competition",
                subject_code=subj_code,
                query_string=resolved_query,
            )
            return plan, not requires_llm, "ranking"

        # ── Intent 5: Absentee Analysis ────────────────────────────────────
        if re.search(r"\b(absent|absentee|absentees)\b", q_lower):
            subj_code = schema.resolve_subject(q_lower)
            plan = QueryPlan(
                operation="absentee_analysis",
                target="subject" if subj_code else "class",
                filters=demog_filters + single_sem_filter,
                subject_code=subj_code,
                limit=20,
                meta={"query_string": resolved_query},
            )
            return plan, not requires_llm, "absentee_analysis"

        # ── Intent 6: Comparisons (Semesters, Communities, Subjects, Gender) ─
        if re.search(r"\b(compare|comparison|difference\s+between|versus|vs|across)\b", q_lower):
            if len(sems_found) >= 2:
                plan = QueryPlan(
                    operation="semester_comparison",
                    target="class",
                    compare_groups=[{"semester": sems_found[0]}, {"semester": sems_found[1]}],
                    meta={"query_string": resolved_query},
                )
                return plan, not requires_llm, "semester_comparison"

            found_subjects = []
            for token in q_lower.split():
                res_code = schema.resolve_subject(token)
                if res_code and res_code not in found_subjects:
                    found_subjects.append(res_code)

            if len(found_subjects) >= 2:
                plan = QueryPlan(
                    operation="comparison",
                    target="subject",
                    compare_groups=[{"code": found_subjects[0]}, {"code": found_subjects[1]}],
                    meta={"query_string": resolved_query},
                )
                return plan, not requires_llm, "subject_comparison"

            plan = QueryPlan(
                operation="comparison",
                target="gender",
                compare_groups=[{"gender": "Male"}, {"gender": "Female"}],
                meta={"query_string": resolved_query},
            )
            return plan, not requires_llm, "gender_comparison"

        # ── Intent 7: Failed Students / Arrears Filtering ──────────────────
        if re.search(r"\b(failed|fail|arrear|arrears|backlog|backlogs|ra)\b", q_lower):
            match_gt = re.search(r"(?:more than|greater than|>)\s*(\d+|one|two|three|four|five)\s*subject", q_lower)
            threshold = 1
            if match_gt:
                t_str = match_gt.group(1)
                threshold = self.WORD_TO_NUM.get(t_str, int(t_str) if t_str.isdigit() else 2) + 1
            elif "more than" in q_lower:
                threshold = 3

            subj_code = schema.resolve_subject(q_lower)
            if subj_code:
                plan = QueryPlan(
                    operation="retrieval",
                    target="subject",
                    subject_code=subj_code,
                    filters=demog_filters + single_sem_filter,
                    limit=20,
                    meta={"query_string": resolved_query, "failed_in_subject": True},
                )
                return plan, not requires_llm, "subject_fail"

            cond_filters = [FilterCondition(field="failed_core_count", op=">=", val=threshold)] + demog_filters + single_sem_filter
            plan = QueryPlan(
                operation="conditional",
                target="student",
                filters=cond_filters,
                limit=15,
                meta={"failed_threshold": threshold, "query_string": resolved_query},
            )
            return plan, not requires_llm, "failed_list"

        # ── Intent 8: Specific Subject Statistics & Pass Rates ─────────────
        resolved_subj = schema.resolve_subject(q_lower)
        is_threshold_filter = bool(
            demog_filters
            or re.search(r"\b(above|below|greater than|less than|more than|between|scored|students)\b", q_lower)
        )
        if (
            resolved_subj
            and not is_threshold_filter
            and re.search(r"\b(subject|course|pass|mark|marks|average|stats|score|performance|detail|details)\b", q_lower)
        ):
            plan = QueryPlan(
                operation="retrieval",
                target="subject",
                subject_code=resolved_subj,
                meta={"query_string": resolved_query},
            )
            return plan, not requires_llm, "subject_stats"

        # ── Intent 9: Semester / Backlog Analysis ──────────────────────────
        if any(k in q_lower for k in ["semester", "sem comparison", "arrear vs core", "core vs arrear", "backlog pass"]):
            plan = QueryPlan(
                operation="semester_comparison",
                target="class",
                meta={"query_string": resolved_query},
            )
            return plan, not requires_llm, "semester_comparison"

        # ── Intent 10: Performance Distribution / Grade Categories ─────────
        if any(k in q_lower for k in ["distribution", "distinction", "first class", "bands", "ranges"]):
            plan = QueryPlan(
                operation="distribution",
                target="class",
                filters=demog_filters + single_sem_filter,
                meta={"query_string": resolved_query},
            )
            return plan, not requires_llm, "distribution"

        # ── Intent 11: Individual Student Lookup ───────────────────────────
        reg_match = re.search(r"\b\d{2}[a-zA-Z]{2,5}\d{3,8}\b", resolved_query)
        if not reg_match and any(k in q_lower for k in ["register", "registration", "reg no", "regno"]):
            alt_reg = re.search(r"(?:register\s*number|registration\s*number|reg\s*no|regno)\s*(?:is|for|:)?\s*([a-zA-Z0-9]{5,20})", resolved_query, re.IGNORECASE)
            if alt_reg:
                reg_match = alt_reg

        target_name = None
        if not reg_match:
            for s in schema.raw_results:
                s_name = str(s.get("name", "")).strip().lower()
                if len(s_name) > 3 and s_name in q_lower:
                    target_name = s.get("name")
                    break

        if reg_match or target_name:
            search_val = reg_match.group(1) if (reg_match and reg_match.lastindex) else (reg_match.group(0) if reg_match else target_name)
            plan = QueryPlan(
                operation="retrieval",
                target="student",
                filters=[],
                meta={"query_string": search_val},
            )
            return plan, not requires_llm, "student_lookup"

        # ── Intent 12: Pass Percentage & Overall Class Statistics ──────────
        if any(k in q_lower for k in [
            "pass percentage", "pass rate", "how many passed", "how many students passed",
            "how is the class performing", "average marks", "average mark", "class average", "summary", "overview",
        ]):
            plan = QueryPlan(
                operation="aggregation",
                target="class",
                filters=demog_filters + single_sem_filter,
                meta={"query_string": resolved_query},
            )
            return plan, not requires_llm, "pass_percentage"

        # ── Follow-up D: Evaluative / Interpretive Follow-up on Prior Analysis ──
        if memory and memory.has_valid_analysis() and (
            hints.get("evaluative_follow_up") or memory.is_evaluative_follow_up(q_lower)
        ):
            prior_analysis = memory.last_analysis
            prior_plan: QueryPlan = prior_analysis["plan"]
            prior_meta = dict(prior_plan.meta or {})
            inherited_intent = prior_analysis.get("intent", "analysis")
            follow_up_plan = replace(
                prior_plan,
                filters=list(prior_plan.filters),
                group_by=list(prior_plan.group_by),
                aggregations=list(prior_plan.aggregations),
                compare_groups=list(prior_plan.compare_groups),
                meta={
                    **prior_meta,
                    "follow_up_interpretation": True,
                    "original_query": query,
                    "inherited_intent": inherited_intent,
                },
            )
            return follow_up_plan, False, f"{inherited_intent}_followup"

        # ── Intent 13: Complex Multi-Condition vs General Synthesis ────────
        is_complex_filter = bool(
            (demog_filters or resolved_subj)
            and any(k in q_lower for k in ["above", "below", "less than", "greater than", "more than", "between", "scored", "passed", "students"])
            and not requires_llm
        )
        if is_complex_filter:
            plan = QueryPlan(
                operation="aggregation",
                target="class",
                filters=demog_filters + single_sem_filter,
                subject_code=resolved_subj,
                meta={"query_string": resolved_query, "try_llm_plan": True},
            )
            return plan, False, "needs_llm_plan"

        plan = QueryPlan(
            operation="aggregation",
            target="class",
            filters=demog_filters + single_sem_filter,
            meta={"query_string": resolved_query, "open_ended": True},
        )
        return plan, False, "general_synthesis"

    # ── Safe Structured JSON QueryPlan Parsing (LLM-Assisted) ──────────

    @staticmethod
    def build_llm_planning_prompt(query: str, schema: AcademicSchema) -> str:
        """Compact prompt asking Qwen to emit strictly a JSON QueryPlan."""
        schema_str = ContextBuilder.build_planner_schema_summary(schema)
        return (
            "Convert the faculty question into a JSON QueryPlan using ONLY allowed fields.\n"
            "Allowed operations: retrieval, conditional, aggregation, group_by, ranking, comparison, distribution, semester_comparison, absentee_analysis, subject_ranking, arrear_ranking, community_analysis.\n"
            "Allowed operators: ==, !=, >, >=, <, <=, in, contains, between.\n"
            "Student fields: name, register_no, gender, community, semester, total, rank, dense_rank, failed_core_count, absent_core_count, all_core_passed, total_backlog_count, marks.<SUBJECT_CODE>.\n"
            f"{schema_str}\n\n"
            "Return JSON ONLY with keys: operation, target, filters (list of {field, op, val}), group_by, order_by, order_dir, limit, target_rank, ranking_policy, subject_code.\n"
            f"Question: {query}"
        )

    @staticmethod
    def parse_llm_plan_json(raw_text: str, schema: AcademicSchema, original_query: str) -> QueryPlan | None:
        """Strictly parse JSON output into a QueryPlan; returns None if malformed."""
        if not raw_text:
            return None
        cleaned = raw_text.strip()
        match = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if not match:
            return None
        try:
            obj = json.loads(match.group(0))
        except json.JSONDecodeError:
            return None
        if not isinstance(obj, dict):
            return None

        op = str(obj.get("operation", "")).strip()
        if not op:
            return None

        filters: list[FilterCondition] = []
        for f in obj.get("filters") or []:
            if isinstance(f, dict) and "field" in f and "op" in f and "val" in f:
                filters.append(FilterCondition(field=str(f["field"]), op=str(f["op"]), val=f["val"]))

        group_by = [str(g) for g in (obj.get("group_by") or []) if isinstance(g, str)]
        subj_code = obj.get("subject_code")
        if isinstance(subj_code, str) and subj_code:
            resolved = schema.resolve_subject(subj_code) or subj_code
        else:
            resolved = None

        try:
            limit = int(obj.get("limit") or 15)
        except (ValueError, TypeError):
            limit = 15

        target_rank = obj.get("target_rank")
        if target_rank is not None:
            try:
                target_rank = int(target_rank)
            except (ValueError, TypeError):
                target_rank = None

        return QueryPlan(
            operation=op,
            target=str(obj.get("target") or "student"),
            filters=filters,
            group_by=group_by,
            order_by=str(obj.get("order_by") or ""),
            order_dir=str(obj.get("order_dir") or "desc"),
            limit=limit,
            target_rank=target_rank,
            ranking_policy=str(obj.get("ranking_policy") or "competition"),
            subject_code=resolved,
            meta={"query_string": original_query, "llm_planned": True},
        )
