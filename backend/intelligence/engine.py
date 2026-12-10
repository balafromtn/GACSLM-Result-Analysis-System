"""
engine.py — Generic Safe Query Execution Engine for Academic Datasets.

Performs all analytical operations in deterministic Python/Pandas backed by a cached,
versioned AcademicDataStore:
  - Retrieval (O(1) reg lookup, subject details, subject failers)
  - Filtering & Multi-condition Conditional Analysis
  - Aggregation
  - Grouping (Gender, Community, etc.)
  - Ranking (Student totals, Subject failure/pass rates, Most arrears)
  - Group, Subject & Cross-Semester Comparisons
  - Absentee Analysis (Fully absent vs partial/subject-wise absent)
  - Distribution & Performance Bands
"""

from dataclasses import dataclass, field, replace
import json
import statistics
import time
from typing import Any
import pandas as pd

from .data_store import AcademicDataStore, global_data_store_registry
from .schema import AcademicSchema, roman_to_int


@dataclass
class FilterCondition:
    field: str
    op: str
    val: Any


@dataclass
class AggregationSpec:
    field: str
    func: str  # count, sum, mean, median, min, max, pass_percentage, fail_percentage
    alias: str = ""


@dataclass
class QueryPlan:
    operation: str
    target: str = "class"  # student, subject, class, gender, community
    filters: list[FilterCondition] = field(default_factory=list)
    group_by: list[str] = field(default_factory=list)
    aggregations: list[AggregationSpec] = field(default_factory=list)
    order_by: str = ""
    order_dir: str = "desc"  # asc or desc
    limit: int = 10
    offset: int = 0
    target_rank: int | None = None
    ranking_policy: str = "competition"  # competition, dense, positional
    subject_code: str | None = None
    compare_groups: list[dict[str, Any]] = field(default_factory=list)
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass
class QueryResult:
    operation: str
    success: bool
    data: Any
    summary_markdown: str
    verified_facts: list[str]
    execution_time_ms: float
    error: str | None = None
    methodology: str = ""
    applied_filters: list[dict[str, Any]] = field(default_factory=list)
    total_matched: int = 0
    cache_hit: bool = False


def _to_number(val: Any) -> float | None:
    """Safely coerce numeric strings to float without treating '-' or 'AA' as zero."""
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        s = val.strip()
        if not s or s in ("-", "AA", "ABSENT", "AB", "aa", "absent", "ab"):
            return None
        try:
            return float(s)
        except ValueError:
            return None
    return None


class AcademicQueryEngine:
    """
    Executes validated query plans deterministically against the cached AcademicDataStore.
    Strictly forbids code execution; uses bounded analytical operations only.
    """

    def __init__(self, raw_results: list[dict], store: AcademicDataStore | None = None):
        self.raw_results = raw_results or []
        self.store = store or global_data_store_registry.get_or_create(self.raw_results)
        self.schema = self.store.schema
        self.students = self.store.students
        self.subject_stats = self.store.subject_stats
        self.semester_stats = self.store.semester_stats
        self.df: pd.DataFrame = self.store.df

    @staticmethod
    def _plan_cache_key(plan: QueryPlan) -> str:
        payload = {
            "operation": plan.operation,
            "target": plan.target,
            "filters": [(f.field, f.op, f.val) for f in plan.filters],
            "group_by": plan.group_by,
            "aggregations": [(a.field, a.func, a.alias) for a in plan.aggregations],
            "order_by": plan.order_by,
            "order_dir": plan.order_dir,
            "limit": plan.limit,
            "offset": plan.offset,
            "target_rank": plan.target_rank,
            "ranking_policy": plan.ranking_policy,
            "subject_code": plan.subject_code,
            "compare_groups": plan.compare_groups,
            # Exclude non-execution metadata like original_query so identical queries hit cache
            "exec_meta": {
                k: v for k, v in (plan.meta or {}).items()
                if k in ("topper_only", "failed_threshold", "failed_in_subject", "query_string", "extremum", "focus", "include_arrears")
            },
        }
        return json.dumps(payload, sort_keys=True, default=str)

    # ── Safe Query Plan Validation ──────────────────────────────────────

    def validate_plan(self, plan: QueryPlan) -> tuple[bool, str]:
        """Verify that the QueryPlan references valid operations, fields, and operators."""
        if not self.students:
            return False, "No student examination records available."

        if plan.operation not in self.schema.to_metadata_dict()["allowed_operations"]:
            return False, f"Unsupported operation '{plan.operation}'."

        for f in plan.filters:
            if not self.schema.validate_field(f.field):
                return False, f"Invalid filter field '{f.field}'."
            if f.op not in self.schema.ALLOWED_OPERATORS:
                return False, f"Unsupported operator '{f.op}'."

        for g in plan.group_by:
            if not self.schema.validate_field(g):
                return False, f"Invalid group_by field '{g}'."

        for a in plan.aggregations:
            if a.func not in self.schema.ALLOWED_AGGREGATIONS:
                return False, f"Unsupported aggregation function '{a.func}'."
            if a.field != "*" and not self.schema.validate_field(a.field):
                return False, f"Invalid aggregation field '{a.field}'."

        allowed_subject_order_fields = {
            "fail_percentage", "pass_percentage", "avg_marks", "median_marks",
            "failed", "absent", "attempted", "passed", "max_marks", "min_marks",
        }
        if plan.order_by:
            if plan.operation == "subject_ranking":
                if plan.order_by not in allowed_subject_order_fields:
                    return False, f"Invalid subject order_by field '{plan.order_by}'."
            elif not self.schema.validate_field(plan.order_by):
                return False, f"Invalid order_by field '{plan.order_by}'."

        if plan.limit <= 0 or plan.limit > 50:
            plan.limit = 10  # Enforce safety ceiling
        if plan.offset < 0:
            plan.offset = 0

        return True, "Valid"

    # ── Query Dispatcher ───────────────────────────────────────────────

    def execute(self, plan: QueryPlan) -> QueryResult:
        """Safely executes a query plan and returns structured, verified results (cached per dataset)."""
        start_t = time.perf_counter()
        valid, err_msg = self.validate_plan(plan)
        if not valid:
            return QueryResult(
                operation=plan.operation,
                success=False,
                data=None,
                summary_markdown=f"⚠️ Query validation error: {err_msg}",
                verified_facts=[f"Error: {err_msg}"],
                execution_time_ms=round((time.perf_counter() - start_t) * 1000, 2),
                error=err_msg
            )

        cache_key = self._plan_cache_key(plan)
        cached = self.store.get_cached_result(cache_key)
        if cached is not None:
            return replace(
                cached,
                execution_time_ms=round((time.perf_counter() - start_t) * 1000, 2),
                cache_hit=True,
            )

        try:
            if plan.operation == "ranking":
                res = self._execute_ranking(plan)
            elif plan.operation == "retrieval":
                res = self._execute_retrieval(plan)
            elif plan.operation == "aggregation":
                res = self._execute_aggregation(plan)
            elif plan.operation == "group_by":
                res = self._execute_group_by(plan)
            elif plan.operation == "comparison":
                res = self._execute_comparison(plan)
            elif plan.operation == "conditional":
                res = self._execute_conditional(plan)
            elif plan.operation == "distribution":
                res = self._execute_distribution(plan)
            elif plan.operation == "semester_comparison":
                res = self._execute_semester_comparison(plan)
            elif plan.operation == "absentee_analysis":
                res = self._execute_absentee_analysis(plan)
            elif plan.operation == "subject_ranking":
                res = self._execute_subject_ranking(plan)
            elif plan.operation == "arrear_ranking":
                res = self._execute_arrear_ranking(plan)
            elif plan.operation == "community_analysis":
                res = self._execute_community_analysis(plan)
            else:
                res = self._execute_filtering(plan)

            res.applied_filters = [
                {"field": f.field, "op": f.op, "val": f.val} for f in plan.filters
            ]
            res.execution_time_ms = round((time.perf_counter() - start_t) * 1000, 2)
            res.cache_hit = False
            self.store.set_cached_result(cache_key, res)
            return res

        except Exception as e:
            return QueryResult(
                operation=plan.operation,
                success=False,
                data=None,
                summary_markdown=f"⚠️ Failed to execute analytical query: {str(e)}",
                verified_facts=[f"Execution exception: {str(e)}"],
                execution_time_ms=round((time.perf_counter() - start_t) * 1000, 2),
                error=str(e)
            )

    # ── Helper Filtering ────────────────────────────────────────────────

    def _apply_filters(self, students: list[dict], filters: list[FilterCondition]) -> list[dict]:
        """Apply safe filter conditions to student records."""
        results = students
        for f in filters:
            filtered = []
            for s in results:
                if f.field == "semester":
                    sem_list = [str(x).upper() for x in s.get("semesters_present", [])]
                    target_sem = str(f.val).strip().upper()
                    if f.op == "==" and target_sem in sem_list:
                        filtered.append(s)
                    elif f.op == "!=" and target_sem not in sem_list:
                        filtered.append(s)
                    continue

                val = s.get(f.field)
                if val is None:
                    continue

                if f.op == "==":
                    if isinstance(f.val, bool):
                        if bool(val) is f.val:
                            filtered.append(s)
                    elif str(val).lower() == str(f.val).lower():
                        filtered.append(s)
                elif f.op == "!=":
                    if isinstance(f.val, bool):
                        if bool(val) is not f.val:
                            filtered.append(s)
                    elif str(val).lower() != str(f.val).lower():
                        filtered.append(s)
                elif f.op in (">", ">=", "<", "<=", "between"):
                    num_val = _to_number(val)
                    if num_val is None:
                        continue
                    if f.op == ">" and num_val > float(f.val):
                        filtered.append(s)
                    elif f.op == ">=" and num_val >= float(f.val):
                        filtered.append(s)
                    elif f.op == "<" and num_val < float(f.val):
                        filtered.append(s)
                    elif f.op == "<=" and num_val <= float(f.val):
                        filtered.append(s)
                    elif f.op == "between" and isinstance(f.val, (list, tuple)) and len(f.val) == 2:
                        if float(f.val[0]) <= num_val <= float(f.val[1]):
                            filtered.append(s)
                elif f.op == "in":
                    if isinstance(f.val, (list, set, tuple)):
                        lowered = {str(x).lower() for x in f.val}
                        if str(val).lower() in lowered:
                            filtered.append(s)
                elif f.op == "contains":
                    if str(f.val).lower() in str(val).lower():
                        filtered.append(s)
            results = filtered
        return results

    # ── Execution Handlers ──────────────────────────────────────────────

    @staticmethod
    def _assign_filtered_ranks(
        scored_items: list[dict[str, Any]],
        score_key: str,
        reverse: bool = True,
    ) -> tuple[list[dict[str, Any]], int]:
        """Sort scored records and compute filtered competition, dense, and positional ranks."""
        ordered = sorted(scored_items, key=lambda item: item[score_key], reverse=reverse)
        ranked: list[dict[str, Any]] = []
        dense_rank = 0
        prev_score = None
        for idx, item in enumerate(ordered):
            pos_rank = idx + 1
            score = item[score_key]
            if idx > 0 and score == prev_score:
                comp_rank = ranked[idx - 1]["_filtered_comp_rank"]
            else:
                comp_rank = pos_rank
                dense_rank += 1
                prev_score = score
            ranked.append({
                **item,
                "_filtered_comp_rank": comp_rank,
                "_filtered_dense_rank": dense_rank,
                "_filtered_pos_rank": pos_rank,
            })
        return ranked, dense_rank

    @staticmethod
    def _format_filter_scope(filters: list[FilterCondition]) -> str:
        if not filters:
            return "class"
        parts = [f"{f.val}" if f.field in ("gender", "community") else f"{f.field} {f.op} {f.val}" for f in filters]
        return " / ".join(parts)

    def _execute_ranking(self, plan: QueryPlan) -> QueryResult:
        """
        Reusable filtered ranking engine supporting:
          - Arbitrary rank N (1, 2, 3, ...), Top N, Bottom N, and Lowest/Highest
          - Gender, community, semester, and combined filters applied BEFORE ranking
          - Competition, dense, and positional ranking policies with tie handling
          - Subject-specific and semester-specific rankings
        """
        data_pool = self._apply_filters(self.students, plan.filters)
        scope_label = self._format_filter_scope(plan.filters)

        if not data_pool:
            return QueryResult(
                operation="ranking",
                success=True,
                data=[],
                summary_markdown=f"No students match the specified criteria ({scope_label}).",
                verified_facts=[f"No matching student records found for {scope_label}."],
                execution_time_ms=0.0,
                total_matched=0,
            )

        reverse = (plan.order_dir.lower() != "asc")
        policy = plan.ranking_policy if plan.ranking_policy in ("competition", "dense", "positional") else "competition"
        target_rank = plan.target_rank
        if target_rank is None and (plan.limit == 1 or plan.meta.get("topper_only")):
            target_rank = 1

        # Determine semester-specific total if a non-current semester filter is active
        sem_filter = next(
            (str(f.val).strip().upper() for f in plan.filters if f.field == "semester" and f.op == "=="),
            None,
        )
        non_current_sem = (
            sem_filter
            and self.schema.current_semester_str
            and sem_filter != self.schema.current_semester_str.upper()
        )

        # Build eligible scored pool (never rank fully absent/ungraded students as numeric scorers)
        scored_items: list[dict[str, Any]] = []
        excluded_absent_or_ungraded = 0
        if plan.subject_code:
            code = plan.subject_code
            title = self.schema.core_subjects.get(code) or self.schema.arrear_subjects.get(code, code)
            metric_label = f"{code} ({title})"
            score_key = "subject_score"
            for s in data_pool:
                m_str = s.get(f"marks.{code}")
                if m_str is None:
                    m_str = s.get("marks", {}).get(code)
                if m_str is None:
                    for arr in s.get("arrear_attempts", []):
                        if arr.get("code") == code:
                            m_str = arr.get("total")
                            break
                m_val = _to_number(m_str)
                if m_val is not None:
                    scored_items.append({**s, "subject_score": int(m_val) if m_val.is_integer() else m_val})
                else:
                    excluded_absent_or_ungraded += 1
        elif non_current_sem:
            metric_label = f"Semester {sem_filter} marks"
            score_key = "semester_score"
            for s in data_pool:
                if sem_filter in s.get("semester_totals", {}):
                    scored_items.append({**s, "semester_score": s["semester_totals"][sem_filter]})
                else:
                    excluded_absent_or_ungraded += 1
        else:
            order_field = plan.order_by or "total"
            metric_label = "overall core marks" if order_field == "total" else order_field
            score_key = order_field
            for s in data_pool:
                if order_field in ("total", "current_semester_total") and not s.get("has_numeric_mark"):
                    excluded_absent_or_ungraded += 1
                    continue
                val = _to_number(s.get(order_field))
                if val is None:
                    excluded_absent_or_ungraded += 1
                    continue
                scored_items.append(s)

        if not scored_items:
            return QueryResult(
                operation="ranking",
                success=True,
                data=[],
                summary_markdown=f"No students in **{scope_label}** have recorded numeric marks for **{metric_label}**.",
                verified_facts=[f"0 scored students in {scope_label} for {metric_label}."],
                execution_time_ms=0.0,
                total_matched=0,
            )

        ranked_pool, max_dense_rank = self._assign_filtered_ranks(scored_items, score_key=score_key, reverse=reverse)
        policy_key = {
            "competition": "_filtered_comp_rank",
            "dense": "_filtered_dense_rank",
            "positional": "_filtered_pos_rank",
        }[policy]

        # ── Specific Target Rank (Rank 1, 2, 3, ..., Lowest) ─────────────────
        if target_rank is not None:
            if target_rank <= 0 or target_rank > len(ranked_pool) or (policy == "dense" and target_rank > max_dense_rank):
                msg = (
                    f"Rank **{target_rank}** is not available for **{scope_label}** "
                    f"(only **{len(ranked_pool)}** scored student(s) across **{max_dense_rank}** distinct score tier(s))."
                )
                return QueryResult(
                    operation="ranking",
                    success=True,
                    data=[],
                    summary_markdown=msg,
                    verified_facts=[msg.replace("**", "")],
                    execution_time_ms=0.0,
                    methodology=f"Filtered first ({scope_label}); ranked {len(ranked_pool)} scored student(s) under {policy} policy.",
                    total_matched=0,
                )

            matches = [item for item in ranked_pool if item[policy_key] == target_rank]
            if not matches and policy == "competition":
                dense_matches = [item for item in ranked_pool if item["_filtered_dense_rank"] == target_rank]
                tie_msg = (
                    f"No student holds **Competition Rank {target_rank}** in **{scope_label}** due to a tie at an earlier rank. "
                )
                if dense_matches:
                    d_names = ", ".join(f"**{m['name']}** (`{m['register_no']}`, {m[score_key]} marks)" for m in dense_matches)
                    tie_msg += f"Under **Dense Ranking**, Rank {target_rank} is {d_names} (Competition Rank {dense_matches[0]['_filtered_comp_rank']})."
                return QueryResult(
                    operation="ranking",
                    success=True,
                    data=[],
                    summary_markdown=tie_msg,
                    verified_facts=[tie_msg.replace("**", "")],
                    execution_time_ms=0.0,
                    methodology=f"Competition ranking (1,1,3); excluded {excluded_absent_or_ungraded} absent/ungraded student(s).",
                    total_matched=0,
                )

            direction_word = "highest" if reverse else "lowest"
            ordinal_phrase = "topper" if (target_rank == 1 and reverse) else f"Rank {target_rank} ({direction_word})"
            scope_prefix = f"{scope_label} " if plan.filters else "class "
            score_val = matches[0][score_key]

            facts = [
                f"Scope: {scope_label}, Metric: {metric_label}, Policy: {policy}",
                f"Requested Rank: {target_rank} ({direction_word}), Score: {score_val}",
                f"Filtered Competition Rank: {matches[0]['_filtered_comp_rank']}, Dense Rank: {matches[0]['_filtered_dense_rank']}",
                f"Matched Count: {len(matches)}",
                "Students: " + ", ".join(f"{m['name']} ({m['register_no']}, {m['gender']}, {m['community']}, {m[score_key]})" for m in matches),
            ]

            if len(matches) == 1:
                t = matches[0]
                if plan.subject_code:
                    header = f"The **{scope_prefix}{ordinal_phrase}** in **{metric_label}** is **{t['name']}** with **{score_val} marks**."
                elif not reverse and target_rank == 1:
                    header = f"The lowest-scoring student in **{scope_label}** is **{t['name']}** with **{score_val} marks**."
                elif target_rank == 1 and reverse:
                    header = f"The {scope_prefix.lower()}topper is **{t['name']}**."
                else:
                    header = f"The **Rank {target_rank}** ({direction_word}) student in **{scope_label}** is **{t['name']}**."

                lines = [
                    header,
                    "",
                    f"* **Name**: {t['name']}",
                    f"* **Register No**: {t['register_no']}",
                    f"* **Gender / Community**: {t['gender']} / {t['community']}",
                    f"* **{'Subject Mark' if plan.subject_code else 'Total Marks'}**: {score_val}",
                    f"* **Filtered Rank**: Comp Rank **{t['_filtered_comp_rank']}** | Dense Rank **{t['_filtered_dense_rank']}** (out of {len(ranked_pool)} scored)",
                ]
                if plan.subject_code:
                    lines.append(f"* **Overall Total**: {t['total']} (Global Rank {t['rank']})")
            else:
                names = ", ".join(f"**{t['name']}** (`{t['register_no']}`)" for t in matches)
                header = (
                    f"There is a tie for **{scope_prefix}{ordinal_phrase}**"
                    + (f" in **{metric_label}**" if plan.subject_code else "")
                    + f" with **{score_val} marks**:"
                )
                lines = [
                    header,
                    f"* Tied Students: {names}",
                    f"* Filtered Competition Rank: {matches[0]['_filtered_comp_rank']} | Dense Rank: {matches[0]['_filtered_dense_rank']}",
                ]
                for t in matches:
                    lines.append(f"* **{t['name']}** (`{t['register_no']}`, {t['gender']}/{t['community']}): {t[score_key]} marks")

            return QueryResult(
                operation="ranking",
                success=True,
                data=matches,
                summary_markdown="\n".join(lines),
                verified_facts=facts,
                execution_time_ms=0.0,
                methodology=f"Applied {len(plan.filters)} filter(s) before ranking {len(ranked_pool)} scored student(s) ({excluded_absent_or_ungraded} absent/ungraded excluded) under {policy} ranking.",
                total_matched=len(matches),
            )

        # ── Top N or Bottom N ──────────────────────────────────────────────
        items = ranked_pool[plan.offset : plan.offset + plan.limit]
        direction_text = "Top" if reverse else "Lowest"
        lines = [f"### Verified {direction_text} {len(items)} Students ({scope_label}, Total scored: {len(ranked_pool)}):"]
        facts = []
        for s in items:
            lines.append(
                f"* **Rank {s['_filtered_comp_rank']}** (Dense {s['_filtered_dense_rank']}): "
                f"**{s['name']}** (`{s['register_no']}`, {s['gender']}/{s['community']}) — **{s[score_key]} marks**"
            )
            facts.append(
                f"Rank {s['_filtered_comp_rank']} (Dense {s['_filtered_dense_rank']}): "
                f"{s['name']} ({s['register_no']}, {s['gender']}, {s['community']}) - {s[score_key]}"
            )

        return QueryResult(
            operation="ranking",
            success=True,
            data=items,
            summary_markdown="\n".join(lines),
            verified_facts=facts,
            execution_time_ms=0.0,
            methodology=f"Filtered first ({scope_label}); excluded {excluded_absent_or_ungraded} absent/ungraded student(s).",
            total_matched=len(ranked_pool),
        )

    def _execute_retrieval(self, plan: QueryPlan) -> QueryResult:
        """Retrieves individual student records, subject profiles, or subject failers."""
        query_str = str(plan.meta.get("query_string", "")).strip().lower()

        # Subject-specific failed students list ("Who failed in Java?")
        if plan.target == "subject" and plan.subject_code and plan.meta.get("failed_in_subject"):
            code = plan.subject_code
            st = self.subject_stats.get(code)
            if not st:
                return QueryResult(
                    operation="retrieval",
                    success=False,
                    data=None,
                    summary_markdown=f"No subject data found for code '{code}'.",
                    verified_facts=[],
                    execution_time_ms=0.0,
                )

            pool = self._apply_filters(self.students, plan.filters)
            failed_list = []
            absent_list = []
            for s in pool:
                if any(fc["code"] == code for fc in s["failed_core_subjects"]):
                    fc = next(fc for fc in s["failed_core_subjects"] if fc["code"] == code)
                    failed_list.append({**s, "subject_mark": fc["marks"], "subject_result": fc["result"]})
                elif any(ac["code"] == code for ac in s["absent_core_subjects"]):
                    absent_list.append(s)
                else:
                    for arr in s["arrear_attempts"]:
                        if arr["code"] == code:
                            if arr["result"] in ("AA", "ABSENT", "AB"):
                                absent_list.append(s)
                            elif arr["result"] != "PASS":
                                failed_list.append({**s, "subject_mark": arr["total"], "subject_result": arr["result"]})

            page = failed_list[plan.offset : plan.offset + plan.limit]
            lines = [
                f"### Students Who Failed in **{code} ({st['title']})** ({len(failed_list)} failed, {len(absent_list)} absent):",
                "",
            ]
            facts = [
                f"Subject: {code} ({st['title']})",
                f"Failed Count: {len(failed_list)}, Absent Count: {len(absent_list)}, Pass Rate: {st['pass_percentage']}%",
            ]
            if not failed_list:
                lines.append(f"No students failed in **{code} ({st['title']})**.")
            else:
                for s in page:
                    lines.append(
                        f"* **{s['name']}** (`{s['register_no']}`, {s['community']}/{s['gender']}): "
                        f"Mark **{s['subject_mark']}** ({s['subject_result']})"
                    )
                    facts.append(f"{s['name']} ({s['register_no']}): {s['subject_mark']} ({s['subject_result']})")
                if len(failed_list) > plan.offset + len(page):
                    lines.append(f"* *...and {len(failed_list) - (plan.offset + len(page))} more student(s).*")

            if absent_list:
                abs_names = ", ".join(f"**{a['name']}** (`{a['register_no']}`)" for a in absent_list[:10])
                lines.append("")
                lines.append(f"* **Absent (separate from failed)**: {abs_names}")
                facts.append(f"Absent in {code}: " + ", ".join(f"{a['name']} ({a['register_no']})" for a in absent_list[:10]))

            return QueryResult(
                operation="retrieval",
                success=True,
                data=failed_list,
                summary_markdown="\n".join(lines),
                verified_facts=facts,
                execution_time_ms=0.0,
                methodology="Absent students (AA/AB/ABSENT) are separated from failed students (RA/F/U or <40).",
                total_matched=len(failed_list),
            )

        # Subject details query
        if plan.target == "subject" and plan.subject_code:
            code = plan.subject_code
            st = self.subject_stats.get(code)
            if not st:
                return QueryResult(
                    operation="retrieval",
                    success=False,
                    data=None,
                    summary_markdown=f"No subject data found for code '{code}'.",
                    verified_facts=[],
                    execution_time_ms=0.0
                )
            lines = [
                f"### Course Details: **{code} ({st['title']})**",
                "",
                f"* **Appeared Students**: {st['attempted']}",
                f"* **Passed Students**: {st['passed']}",
                f"* **Failed Students**: {st['failed']}",
                f"* **Absent Students**: {st['absent']}",
                f"* **Pass Percentage**: **{st['pass_percentage']}%**",
                f"* **Average Marks**: {st['avg_marks']}",
                f"* **Highest Mark**: {st['max_marks']}",
                f"* **Lowest Mark**: {st['min_marks']}"
            ]
            facts = [
                f"Subject: {code} ({st['title']})",
                f"Pass Rate: {st['pass_percentage']}%",
                f"Appeared: {st['attempted']}, Passed: {st['passed']}, Failed: {st['failed']}, Absent: {st['absent']}",
                f"Average: {st['avg_marks']}, Max: {st['max_marks']}, Min: {st['min_marks']}"
            ]
            return QueryResult(
                operation="retrieval",
                success=True,
                data=st,
                summary_markdown="\n".join(lines),
                verified_facts=facts,
                execution_time_ms=0.0,
                methodology="Subject pass % = Passed / Attempted (including absent) * 100.",
                total_matched=1,
            )

        # O(1) Student lookup by register_no index first, then name substring
        matches = []
        reg_filter = next(
            (str(f.val).strip().lower() for f in plan.filters if f.field == "register_no" and f.op == "=="),
            None,
        )
        lookup_reg = reg_filter or query_str
        if lookup_reg and lookup_reg in self.store.reg_index:
            candidate = self.store.reg_index[lookup_reg]
            if self._apply_filters([candidate], plan.filters):
                matches = [candidate]
        elif query_str:
            pool = self._apply_filters(self.students, plan.filters)
            matches = [
                s for s in pool
                if query_str == s["register_no"].lower() or query_str in s["name"].lower()
            ]
        elif plan.filters:
            matches = self._apply_filters(self.students, plan.filters)

        if not matches:
            return QueryResult(
                operation="retrieval",
                success=True,
                data=[],
                summary_markdown=f"No student record found matching '{query_str or reg_filter}'.",
                verified_facts=[f"No record matching '{query_str or reg_filter}'."],
                execution_time_ms=0.0,
                total_matched=0,
            )

        s = matches[0]
        if not s["has_numeric_mark"] and s["absent_core_count"] > 0:
            status_text = f"Fully absent ({s['absent_core_count']} core subject(s) absent)"
        elif s["all_core_passed"]:
            status_text = "Passed all core subjects"
        else:
            status_text = (
                f"Failed in {s['failed_core_count']} core subject(s)"
                + (f", absent in {s['absent_core_count']}" if s["absent_core_count"] else "")
            )

        lines = [
            f"### Verified Student Profile: **{s['name']}**",
            "",
            f"* **Register No**: `{s['register_no']}`",
            f"* **Rank**: **{s['rank']}** of {len(self.students)}",
            f"* **Total Marks**: **{s['total']}**",
            f"* **Academic Status**: {status_text}",
            f"* **Gender**: {s['gender']}, Community: {s['community']}",
        ]
        if s["arrear_attempts"]:
            lines.append(
                f"* **Separated Totals**: Current Sem: **{s['current_semester_total']}** | "
                f"Arrear Total: **{s['arrear_total']}** | Overall Total: **{s['overall_total']}**"
            )
        lines.extend(["", "**Subject-wise Marks:**"])

        facts = [
            f"Student: {s['name']} ({s['register_no']})",
            f"Rank: {s['rank']}, Current Sem Total: {s['total']}, Arrear Total: {s['arrear_total']}, Overall Total: {s['overall_total']}",
            f"Gender: {s['gender']}, Community: {s['community']}",
            f"Status: {status_text}",
        ]
        if s["failed_core_subjects"]:
            failed_codes = ", ".join(f"{fc['code']} ({fc['marks']})" for fc in s["failed_core_subjects"])
            facts.append(f"Failed Core Subjects: {failed_codes}")
        for c, m in s["marks"].items():
            title = self.schema.core_subjects.get(c, c)
            lines.append(f"* {c} ({title}): **{m}**")
            facts.append(f"{c}: {m}")

        if s["arrear_attempts"]:
            lines.append("")
            lines.append("**Arrear Papers Attempted:**")
            for arr in s["arrear_attempts"]:
                lines.append(f"* {arr['code']} ({arr['title']}): {arr['total']} ({arr['result']})")
                facts.append(f"Arrear {arr['code']}: {arr['total']} ({arr['result']})")

        return QueryResult(
            operation="retrieval",
            success=True,
            data=s,
            summary_markdown="\n".join(lines),
            verified_facts=facts,
            execution_time_ms=0.0,
            methodology="Current-semester total sums numeric core-semester marks only; arrear marks are tracked separately.",
            total_matched=len(matches),
        )

    def _execute_aggregation(self, plan: QueryPlan) -> QueryResult:
        """Executes statistical aggregations (Overall pass %, Class average, Counts)."""
        data_pool = self._apply_filters(self.students, plan.filters)
        total_students = len(data_pool)

        if total_students == 0:
            return QueryResult(
                operation="aggregation",
                success=True,
                data={},
                summary_markdown="No student records match the given criteria.",
                verified_facts=["Count: 0"],
                execution_time_ms=0.0,
                total_matched=0,
            )

        appeared = [s for s in data_pool if s["has_numeric_mark"]]
        appeared_count = len(appeared)

        # Mutually exclusive student classification buckets (no silent reclassification)
        all_passed = [s for s in data_pool if s["all_core_passed"]]
        failed_students = [s for s in data_pool if s["failed_core_count"] > 0]
        partially_absent_only = [
            s for s in data_pool
            if not s["all_core_passed"]
            and s["failed_core_count"] == 0
            and s["has_numeric_mark"]
            and s["absent_core_count"] > 0
            and not s["has_incomplete_result"]
        ]
        fully_absent = [
            s for s in data_pool
            if not s["has_numeric_mark"]
            and s["absent_core_count"] > 0
            and not s["has_incomplete_result"]
        ]
        incomplete_students = [
            s for s in data_pool
            if not s["all_core_passed"]
            and s["failed_core_count"] == 0
            and s["has_incomplete_result"]
        ]

        all_passed_count = len(all_passed)
        failed_count = len(failed_students)
        partially_absent_count = len(partially_absent_only)
        fully_absent_count = len(fully_absent)
        incomplete_count = len(incomplete_students)

        pass_pct = round((all_passed_count / appeared_count) * 100, 2) if appeared_count > 0 else 0.0
        enrolled_pass_pct = round((all_passed_count / total_students) * 100, 2) if total_students > 0 else 0.0

        numeric_totals = [s["total"] for s in data_pool if s["has_numeric_mark"]]
        avg_total = round(statistics.mean(numeric_totals), 2) if numeric_totals else 0.0
        med_total = round(statistics.median(numeric_totals), 2) if numeric_totals else 0.0

        filter_label = ""
        for f in plan.filters:
            filter_label += f" ({f.field}: {f.val})"

        denom_note = (
            f"Pass % = Fully Passed ({all_passed_count}) / Appeared Students ({appeared_count}) = {pass_pct}% "
            f"(excludes {fully_absent_count} fully absent; enrolled rate: {all_passed_count}/{total_students} = {enrolled_pass_pct}%)"
        )

        lines = [
            f"### Verified Class Performance Overview{filter_label}:",
            "",
            f"* **Total Enrolled**: {total_students}",
            f"* **Appeared in Exams (>=1 numeric mark)**: {appeared_count}",
            f"* **Passed All Core Subjects**: **{all_passed_count}**",
            f"* **Students with Failures (Core)**: {failed_count}",
            f"* **Partially Absent (no fails recorded)**: {partially_absent_count}",
            f"* **Fully Absent**: {fully_absent_count}",
            f"* **Incomplete / Unavailable Results**: {incomplete_count}",
            f"* **Overall Pass Percentage (Appeared Basis)**: **{pass_pct}%** ({all_passed_count}/{appeared_count})",
            f"* **Class Average Total**: **{avg_total} marks**",
            f"* **Class Median Total**: **{med_total} marks**",
        ]

        facts = [
            f"Enrolled: {total_students}, Appeared: {appeared_count}, Fully Absent: {fully_absent_count}, Partially Absent (no fails): {partially_absent_count}, Incomplete: {incomplete_count}",
            f"Passed All Subjects: {all_passed_count} ({pass_pct}% of {appeared_count} appeared; {enrolled_pass_pct}% of {total_students} enrolled)",
            f"Students with Failures: {failed_count}",
            f"Average Total: {avg_total}, Median Total: {med_total}",
        ]

        return QueryResult(
            operation="aggregation",
            success=True,
            data={
                "total_students": total_students,
                "appeared_students": appeared_count,
                "passed_students": all_passed_count,
                "failed_students": failed_count,
                "partially_absent_only_students": partially_absent_count,
                "fully_absent_students": fully_absent_count,
                "incomplete_result_students": incomplete_count,
                "pass_percentage": pass_pct,
                "enrolled_pass_percentage": enrolled_pass_pct,
                "average_total": avg_total,
                "median_total": med_total,
                "denominator": "appeared_students",
                "denominator_note": denom_note,
            },
            summary_markdown="\n".join(lines),
            verified_facts=facts,
            execution_time_ms=0.0,
            methodology=denom_note,
            total_matched=total_students,
        )

    def _execute_comparison(self, plan: QueryPlan) -> QueryResult:
        """Compares two or more cohorts (e.g. Male vs Female, Subject A vs Subject B)."""
        # Subject vs Subject Comparison
        if plan.target == "subject" and len(plan.compare_groups) >= 2:
            code1 = plan.compare_groups[0].get("code")
            code2 = plan.compare_groups[1].get("code")
            st1 = self.subject_stats.get(code1, {})
            st2 = self.subject_stats.get(code2, {})

            lines = [
                f"### Subject Comparison: **{code1}** vs **{code2}**",
                "",
                f"| Metric | {code1} ({st1.get('title', '')}) | {code2} ({st2.get('title', '')}) |",
                "| :--- | :--- | :--- |",
                f"| **Pass Percentage** | **{st1.get('pass_percentage')}%** | **{st2.get('pass_percentage')}%** |",
                f"| **Average Mark** | {st1.get('avg_marks')} | {st2.get('avg_marks')} |",
                f"| **Highest Mark** | {st1.get('max_marks')} | {st2.get('max_marks')} |",
                f"| **Failed Count** | {st1.get('failed')} | {st2.get('failed')} |",
                f"| **Absent Count** | {st1.get('absent')} | {st2.get('absent')} |"
            ]
            facts = [
                f"{code1} Pass Rate: {st1.get('pass_percentage')}%, Avg: {st1.get('avg_marks')}",
                f"{code2} Pass Rate: {st2.get('pass_percentage')}%, Avg: {st2.get('avg_marks')}"
            ]
            return QueryResult(
                operation="comparison",
                success=True,
                data={"group1": st1, "group2": st2},
                summary_markdown="\n".join(lines),
                verified_facts=facts,
                execution_time_ms=0.0
            )

        # Gender Comparison (Default Demographic Comparison)
        males = [s for s in self.students if s["gender"].lower() in ["male", "m"]]
        females = [s for s in self.students if s["gender"].lower() in ["female", "f"]]

        def get_cohort_stats(cohort):
            app = [s for s in cohort if s["has_numeric_mark"]]
            passed = [s for s in cohort if s["all_core_passed"]]
            pct = round((len(passed) / len(app)) * 100, 2) if app else 0.0
            tots = [s["total"] for s in cohort if s["total"] > 0]
            avg_t = round(statistics.mean(tots), 2) if tots else 0.0
            return {
                "total": len(cohort),
                "appeared": len(app),
                "passed": len(passed),
                "pass_percentage": pct,
                "average_total": avg_t
            }

        m_stats = get_cohort_stats(males)
        f_stats = get_cohort_stats(females)

        lines = [
            "### Verified Gender Performance Comparison:",
            "",
            "| Metric | Male Students | Female Students |",
            "| :--- | :--- | :--- |",
            f"| **Enrolled** | {m_stats['total']} | {f_stats['total']} |",
            f"| **Appeared** | {m_stats['appeared']} | {f_stats['appeared']} |",
            f"| **Passed All Subjects** | {m_stats['passed']} | {f_stats['passed']} |",
            f"| **Pass Percentage** | **{m_stats['pass_percentage']}%** | **{f_stats['pass_percentage']}%** |",
            f"| **Average Total Marks** | **{m_stats['average_total']}** | **{f_stats['average_total']}** |"
        ]

        facts = [
            f"Male Pass Rate: {m_stats['pass_percentage']}% ({m_stats['passed']}/{m_stats['appeared']}), Avg: {m_stats['average_total']}",
            f"Female Pass Rate: {f_stats['pass_percentage']}% ({f_stats['passed']}/{f_stats['appeared']}), Avg: {f_stats['average_total']}"
        ]

        m_app = m_stats["appeared"]
        f_app = f_stats["appeared"]
        if m_app > 0 and f_app > 0:
            smaller = min(m_app, f_app)
            larger = max(m_app, f_app)
            if smaller < 10 or larger >= 2 * smaller:
                facts.append(
                    f"Sample size context: Male appeared ({m_app}) vs Female appeared ({f_app}) "
                    "— cohort sizes are small or uneven; interpret differences with caution."
                )

        return QueryResult(
            operation="comparison",
            success=True,
            data={"male": m_stats, "female": f_stats},
            summary_markdown="\n".join(lines),
            verified_facts=facts,
            execution_time_ms=0.0
        )

    def _execute_conditional(self, plan: QueryPlan) -> QueryResult:
        """Filters students failing in >N subjects or matching multi-condition criteria."""
        filtered_students = self._apply_filters(self.students, plan.filters)
        if plan.order_by:
            reverse = plan.order_dir.lower() == "desc"
            filtered_students = sorted(
                filtered_students,
                key=lambda s: _to_number(s.get(plan.order_by)) or 0.0,
                reverse=reverse,
            )

        total_matched = len(filtered_students)
        page = filtered_students[plan.offset : plan.offset + plan.limit]

        lines = [
            f"### Verified Query Results ({total_matched} student(s) matched):",
            ""
        ]
        facts = [f"Matched count: {total_matched}"]

        if not filtered_students:
            lines.append("No students matched the specified conditions.")
            return QueryResult(
                operation="conditional",
                success=True,
                data=[],
                summary_markdown="\n".join(lines),
                verified_facts=facts,
                execution_time_ms=0.0,
                total_matched=0,
            )

        for s in page:
            if s["failed_core_count"] > 0:
                fail_names = ", ".join(f"{sub['code']}" for sub in s["failed_core_subjects"])
                lines.append(
                    f"* **{s['name']}** (`{s['register_no']}`, {s['community']}/{s['gender']}): "
                    f"Failed in **{s['failed_core_count']}** subject(s) [{fail_names}] — Current Sem Total: {s['total']}"
                )
                facts.append(
                    f"{s['name']} ({s['register_no']}, {s['community']}): {s['failed_core_count']} fails [{fail_names}], Total: {s['total']}"
                )
            else:
                lines.append(
                    f"* **{s['name']}** (`{s['register_no']}`, {s['community']}/{s['gender']}): "
                    f"Rank **{s['rank']}** — Current Sem Total: **{s['total']}**"
                )
                facts.append(
                    f"{s['name']} ({s['register_no']}, {s['community']}): Rank {s['rank']}, Total: {s['total']}"
                )

        if total_matched > plan.offset + len(page):
            remaining = total_matched - (plan.offset + len(page))
            lines.append(f"* *...and {remaining} more student(s).*")

        return QueryResult(
            operation="conditional",
            success=True,
            data=filtered_students,
            summary_markdown="\n".join(lines),
            verified_facts=facts,
            execution_time_ms=0.0,
            methodology=f"Filtered {len(self.students)} records with {len(plan.filters)} condition(s); showing {len(page)} of {total_matched}.",
            total_matched=total_matched,
        )

    def _execute_distribution(self, plan: QueryPlan) -> QueryResult:
        """Computes performance distributions (Distinction, First Class, Second Class, etc.)."""
        data_pool = self._apply_filters(self.students, plan.filters)
        max_possible = len(self.schema.core_subjects) * 100

        bands = {
            "Distinction (>= 75%)": 0,
            "First Class (60% - 74%)": 0,
            "Second Class (50% - 59%)": 0,
            "Third Class / Pass (40% - 49%)": 0,
            "Arrears / Fail (< 40%)": 0
        }

        for s in data_pool:
            if not s["has_numeric_mark"]:
                continue
            if not s["all_core_passed"]:
                bands["Arrears / Fail (< 40%)"] += 1
                continue

            pct = (s["total"] / max_possible) * 100 if max_possible > 0 else 0
            if pct >= 75:
                bands["Distinction (>= 75%)"] += 1
            elif pct >= 60:
                bands["First Class (60% - 74%)"] += 1
            elif pct >= 50:
                bands["Second Class (50% - 59%)"] += 1
            else:
                bands["Third Class / Pass (40% - 49%)"] += 1

        lines = [
            "### Verified Academic Performance Distribution:",
            "",
            "| Performance Band | Student Count | Percentage |",
            "| :--- | :--- | :--- |"
        ]
        facts = []
        total_appeared = sum(bands.values())
        for b_name, count in bands.items():
            b_pct = round((count / total_appeared) * 100, 2) if total_appeared > 0 else 0.0
            lines.append(f"| **{b_name}** | {count} | {b_pct}% |")
            facts.append(f"{b_name}: {count} ({b_pct}%)")

        return QueryResult(
            operation="distribution",
            success=True,
            data=bands,
            summary_markdown="\n".join(lines),
            verified_facts=facts,
            execution_time_ms=0.0,
            methodology="Distinction >=75%, First Class 60-74%, Second Class 50-59%, Pass 40-49% (core subjects only).",
            total_matched=total_appeared,
        )

    def _execute_semester_comparison(self, plan: QueryPlan) -> QueryResult:
        """Compares requested semesters or core semester performance vs historical arrear papers."""
        requested_sems = [
            str(g.get("semester", "")).strip().upper()
            for g in (plan.compare_groups or [])
            if g.get("semester")
        ]

        if len(requested_sems) >= 2:
            available = sorted(
                self.semester_stats.keys(),
                key=lambda k: self.semester_stats[k]["semester_int"],
            )
            missing = [s for s in requested_sems if s not in self.semester_stats]
            if missing:
                avail_str = ", ".join(available) if available else "None"
                lines = [
                    f"### Semester Comparison Unavailable for: {', '.join(missing)}",
                    "",
                    f"The active dataset only contains records for semester(s): **{avail_str}**.",
                ]
                facts = [
                    f"Missing requested semester(s): {', '.join(missing)}",
                    f"Available semesters in dataset: {avail_str}",
                ]
                for sem_key in available:
                    sd = self.semester_stats[sem_key]
                    lines.append(
                        f"* **Semester {sd['semester']}**: Pass Rate **{sd['pass_percentage']}%** "
                        f"({sd['passed']}/{sd['attempted']} papers, Avg Mark: {sd['avg_marks']})"
                    )
                    facts.append(
                        f"Semester {sd['semester']}: {sd['pass_percentage']}% pass ({sd['passed']}/{sd['attempted']}), Avg: {sd['avg_marks']}"
                    )
                return QueryResult(
                    operation="semester_comparison",
                    success=True,
                    data={"available_semesters": self.semester_stats, "missing": missing},
                    summary_markdown="\n".join(lines),
                    verified_facts=facts,
                    execution_time_ms=0.0,
                    methodology="Only semesters present in scraped subjects are compared; missing semesters are never fabricated.",
                    total_matched=len(available),
                )

            s1 = self.semester_stats[requested_sems[0]]
            s2 = self.semester_stats[requested_sems[1]]
            lines = [
                f"### Verified Semester Comparison: **Semester {s1['semester']}** vs **Semester {s2['semester']}**",
                "",
                f"| Metric | Semester {s1['semester']} | Semester {s2['semester']} |",
                "| :--- | :--- | :--- |",
                f"| **Student Records** | {s1['student_count']} | {s2['student_count']} |",
                f"| **Papers Attempted** | {s1['attempted']} | {s2['attempted']} |",
                f"| **Papers Passed** | {s1['passed']} | {s2['passed']} |",
                f"| **Papers Failed** | {s1['failed']} | {s2['failed']} |",
                f"| **Papers Absent** | {s1['absent']} | {s2['absent']} |",
                f"| **Pass Percentage** | **{s1['pass_percentage']}%** | **{s2['pass_percentage']}%** |",
                f"| **Average Mark** | {s1['avg_marks']} | {s2['avg_marks']} |",
            ]
            facts = [
                f"Semester {s1['semester']}: Pass Rate {s1['pass_percentage']}% ({s1['passed']}/{s1['attempted']}), Avg: {s1['avg_marks']}",
                f"Semester {s2['semester']}: Pass Rate {s2['pass_percentage']}% ({s2['passed']}/{s2['attempted']}), Avg: {s2['avg_marks']}",
            ]
            return QueryResult(
                operation="semester_comparison",
                success=True,
                data={"semester_1": s1, "semester_2": s2},
                summary_markdown="\n".join(lines),
                verified_facts=facts,
                execution_time_ms=0.0,
                methodology="Per-semester paper pass rate = Passed / Attempted papers within that semester.",
                total_matched=2,
            )

        core_att = sum(self.subject_stats[c]["attempted"] for c in self.schema.core_subjects if c in self.subject_stats)
        core_pass = sum(self.subject_stats[c]["passed"] for c in self.schema.core_subjects if c in self.subject_stats)
        core_pct = round((core_pass / core_att) * 100, 2) if core_att > 0 else 0.0

        arr_att = sum(self.subject_stats[c]["attempted"] for c in self.schema.arrear_subjects if c in self.subject_stats)
        arr_pass = sum(self.subject_stats[c]["passed"] for c in self.schema.arrear_subjects if c in self.subject_stats)
        arr_pct = round((arr_pass / arr_att) * 100, 2) if arr_att > 0 else 0.0

        students_with_arr = len([s for s in self.students if s["arrear_attempts"]])

        lines = [
            "### Verified Semester & Backlog Comparison:",
            "",
            f"* **Current Semester**: {self.schema.current_semester_str} ({len(self.schema.core_subjects)} core courses)",
            f"* **Core Paper Pass Rate**: **{core_pct}%** ({core_pass}/{core_att} papers cleared)",
            f"* **Backlog/Arrear Papers Cleared**: **{arr_pct}%** ({arr_pass}/{arr_att} papers cleared)",
            f"* **Students Attempting Arrears**: {students_with_arr} student(s)"
        ]

        facts = [
            f"Core Pass Rate: {core_pct}% ({core_pass}/{core_att})",
            f"Arrear Pass Rate: {arr_pct}% ({arr_pass}/{arr_att})",
            f"Students with Arrears: {students_with_arr}"
        ]

        return QueryResult(
            operation="semester_comparison",
            success=True,
            data={
                "core_pass_rate": core_pct,
                "arrear_pass_rate": arr_pct,
                "students_with_arrears": students_with_arr,
                "semester_breakdown": self.semester_stats,
            },
            summary_markdown="\n".join(lines),
            verified_facts=facts,
            execution_time_ms=0.0,
            methodology="Core papers come from max semester; backlog papers come from prior semesters.",
            total_matched=len(self.semester_stats),
        )

    def _execute_group_by(self, plan: QueryPlan) -> QueryResult:
        """Executes group by operations across categories (e.g., community, gender)."""
        if not plan.group_by:
            return self._execute_aggregation(plan)

        data_pool = self._apply_filters(self.students, plan.filters)
        grp_field = plan.group_by[0]
        grouped: dict[str, list[dict]] = {}
        for s in data_pool:
            val = str(s.get(grp_field, "Unknown"))
            grouped.setdefault(val, []).append(s)

        lines = [
            f"### Verified Breakdown by **{grp_field.capitalize()}**:",
            "",
            f"| {grp_field.capitalize()} | Enrolled | Appeared | Passed All | Pass % | Average Total |",
            "| :--- | :--- | :--- | :--- | :--- | :--- |"
        ]
        facts = []
        summary_stats = {}
        for val, items in sorted(grouped.items()):
            app = [s for s in items if s["has_numeric_mark"]]
            passed = [s for s in items if s["all_core_passed"]]
            pct = round((len(passed) / len(app)) * 100, 2) if app else 0.0
            tots = [s["total"] for s in items if s["total"] > 0]
            avg_t = round(statistics.mean(tots), 2) if tots else 0.0
            lines.append(f"| **{val}** | {len(items)} | {len(app)} | {len(passed)} | **{pct}%** | {avg_t} |")
            facts.append(f"{val}: Enrolled {len(items)}, Appeared {len(app)}, Passed {len(passed)} ({pct}%), Avg {avg_t}")
            summary_stats[val] = {
                "enrolled": len(items),
                "appeared": len(app),
                "passed": len(passed),
                "pass_percentage": pct,
                "average_total": avg_t,
            }

        return QueryResult(
            operation="group_by",
            success=True,
            data={"groups": grouped, "stats": summary_stats},
            summary_markdown="\n".join(lines),
            verified_facts=facts,
            execution_time_ms=0.0,
            methodology=f"Grouped by {grp_field}; Pass % = Passed All Core / Appeared * 100.",
            total_matched=len(data_pool),
        )

    def _execute_absentee_analysis(self, plan: QueryPlan) -> QueryResult:
        """Reports fully absent and partially absent students without mixing them into fails/passes."""
        pool = self._apply_filters(self.students, plan.filters)

        if plan.subject_code:
            code = plan.subject_code
            st = self.subject_stats.get(code, {})
            abs_students = [
                s for s in pool
                if any(a["code"] == code for a in s["absent_core_subjects"] + s["absent_arrear_subjects"])
            ]
            lines = [
                f"### Absentee Report for **{code} ({st.get('title', code)})**: **{len(abs_students)} student(s)**",
                "",
            ]
            facts = [f"Subject {code} Absent Count: {len(abs_students)}"]
            for s in abs_students[plan.offset : plan.offset + plan.limit]:
                lines.append(f"* **{s['name']}** (`{s['register_no']}`, {s['community']}/{s['gender']}): **ABSENT**")
                facts.append(f"Absent: {s['name']} ({s['register_no']})")
            return QueryResult(
                operation="absentee_analysis",
                success=True,
                data={"subject": code, "absent_students": abs_students},
                summary_markdown="\n".join(lines),
                verified_facts=facts,
                execution_time_ms=0.0,
                methodology="Absentee detection checks total/result for AA, AB, ABSENT.",
                total_matched=len(abs_students),
            )

        fully_absent = [s for s in pool if not s["has_numeric_mark"] and s["absent_total_count"] > 0]
        partially_absent = [s for s in pool if s["has_numeric_mark"] and s["absent_total_count"] > 0]
        any_absent = fully_absent + partially_absent

        lines = [
            "### Verified Absentee Analysis:",
            "",
            f"* **Total Students with Any Absence**: **{len(any_absent)}** (out of {len(pool)})",
            f"* **Fully Absent (All Core Papers)**: **{len(fully_absent)}**",
            f"* **Partially Absent (Absent in >=1 Subject)**: **{len(partially_absent)}**",
            "",
        ]
        facts = [
            f"Total Students with Absence: {len(any_absent)} of {len(pool)}",
            f"Fully Absent: {len(fully_absent)}, Partially Absent: {len(partially_absent)}",
        ]

        if fully_absent:
            lines.append("**Fully Absent Students:**")
            for s in fully_absent[: plan.limit]:
                lines.append(f"* **{s['name']}** (`{s['register_no']}`, {s['community']}/{s['gender']})")
                facts.append(f"Fully Absent: {s['name']} ({s['register_no']})")
        if partially_absent:
            lines.append("")
            lines.append("**Partially Absent Students:**")
            for s in partially_absent[: plan.limit]:
                abs_codes = ", ".join(a["code"] for a in s["absent_core_subjects"] + s["absent_arrear_subjects"])
                lines.append(f"* **{s['name']}** (`{s['register_no']}`): Absent in [{abs_codes}]")
                facts.append(f"Partially Absent: {s['name']} ({s['register_no']}) in [{abs_codes}]")

        return QueryResult(
            operation="absentee_analysis",
            success=True,
            data={
                "total_with_absence": len(any_absent),
                "fully_absent": fully_absent,
                "partially_absent": partially_absent,
            },
            summary_markdown="\n".join(lines),
            verified_facts=facts,
            execution_time_ms=0.0,
            methodology="Distinguishes fully absent students (excluded from pass % denominator) from partial absentees.",
            total_matched=len(any_absent),
        )

    def _execute_subject_ranking(self, plan: QueryPlan) -> QueryResult:
        """Ranks subjects by failure rate, pass percentage, or average mark."""
        metric = plan.order_by or "fail_percentage"
        if metric not in ("fail_percentage", "pass_percentage", "avg_marks", "failed", "absent"):
            metric = "fail_percentage"
        reverse = (plan.order_dir.lower() != "asc")

        include_arrears = bool((plan.meta or {}).get("include_arrears"))
        subjects = [
            st for st in self.subject_stats.values()
            if (include_arrears or st["is_core"]) and st["attempted"] > 0
        ]
        subjects.sort(
            key=lambda st: (st.get(metric, 0), st.get("failed", 0)),
            reverse=reverse,
        )
        page = subjects[plan.offset : plan.offset + plan.limit]

        metric_label = metric.replace("_", " ").title()
        lines = [
            f"### Subject Ranking by **{metric_label}** ({'Highest First' if reverse else 'Lowest First'}):",
            "",
            "| Code | Title | Attempted | Failed | Absent | Pass % | Fail % | Avg Mark |",
            "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
        ]
        facts = []
        for st in page:
            lines.append(
                f"| **{st['code']}** | {st['title']} | {st['attempted']} | {st['failed']} | "
                f"{st['absent']} | **{st['pass_percentage']}%** | **{st['fail_percentage']}%** | {st['avg_marks']} |"
            )
            facts.append(
                f"{st['code']} ({st['title']}): Fail Rate {st['fail_percentage']}% ({st['failed']} failed, {st['absent']} absent), Pass Rate {st['pass_percentage']}%, Avg {st['avg_marks']}"
            )

        return QueryResult(
            operation="subject_ranking",
            success=True,
            data=page,
            summary_markdown="\n".join(lines),
            verified_facts=facts,
            execution_time_ms=0.0,
            methodology=f"Core subjects ranked by {metric} ({'desc' if reverse else 'asc'}).",
            total_matched=len(subjects),
        )

    def _execute_arrear_ranking(self, plan: QueryPlan) -> QueryResult:
        """Ranks students with the most backlogs OR finds all students sharing minimum backlogs."""
        pool = self._apply_filters(self.students, plan.filters)
        if not pool:
            return QueryResult(
                operation="arrear_ranking",
                success=True,
                data=[],
                summary_markdown="No students match the specified criteria.",
                verified_facts=["Matched count: 0"],
                execution_time_ms=0.0,
                total_matched=0,
            )

        is_min_query = (plan.order_dir.lower() == "asc" or (plan.meta or {}).get("extremum") == "min")
        if is_min_query:
            include_zero = bool((plan.meta or {}).get("include_zero_backlogs", False))
            excluded_absent_incomplete = [
                s for s in pool
                if s.get("has_incomplete_result")
                or not s.get("has_numeric_mark")
                or (s.get("absent_core_count", 0) > 0 and s["total_backlog_count"] == 0)
            ]
            excluded_regs = {s["register_no"] for s in excluded_absent_incomplete}
            eligible = [s for s in pool if s["register_no"] not in excluded_regs]

            zero_backlog_students = [s for s in eligible if s["total_backlog_count"] == 0]
            positive_backlog_students = [s for s in eligible if s["total_backlog_count"] > 0]

            if not include_zero:
                if not positive_backlog_students:
                    msg = (
                        f"No eligible students have failed/arrear backlogs "
                        f"({len(zero_backlog_students)} clear student(s) with **0** backlogs; "
                        f"{len(excluded_absent_incomplete)} absent/incomplete excluded)."
                    )
                    return QueryResult(
                        operation="arrear_ranking",
                        success=True,
                        data={
                            "min_backlog_count": 0,
                            "count_sharing_minimum": len(zero_backlog_students),
                            "students": [],
                            "zero_backlog_excluded_count": len(zero_backlog_students),
                            "absent_or_incomplete_excluded_count": len(excluded_absent_incomplete),
                        },
                        summary_markdown=msg,
                        verified_facts=[msg.replace("**", "")],
                        execution_time_ms=0.0,
                        methodology="Minimum positive backlog policy (>0 backlogs); zero-backlog and absent/incomplete students excluded.",
                        total_matched=0,
                    )
                target_pool = positive_backlog_students
                policy_note = (
                    f"Evaluated minimum positive backlog count (`backlog_count > 0`); "
                    f"{len(zero_backlog_students)} clear 0-backlog and {len(excluded_absent_incomplete)} absent/incomplete student(s) excluded."
                )
                header_label = "Minimum Positive Backlog Count"
            else:
                target_pool = eligible
                policy_note = (
                    f"Evaluated minimum backlog count including 0-backlog cleared students; "
                    f"{len(excluded_absent_incomplete)} absent/incomplete student(s) excluded."
                )
                header_label = "Minimum Backlog Count (Including Zero)"

            min_backlog = min(s["total_backlog_count"] for s in target_pool)
            winners = [s for s in target_pool if s["total_backlog_count"] == min_backlog]
            winners.sort(key=lambda s: (-s["total"], s["register_no"], s["name"]))
            page = winners[plan.offset : plan.offset + plan.limit]

            lines = [
                f"### Students with Lowest Backlog Count ({header_label} = **{min_backlog}**):",
                "",
                f"* **{header_label}**: **{min_backlog}**",
                f"* **Students Sharing Minimum**: **{len(winners)}**",
            ]
            if not include_zero:
                lines.append(f"* **Zero-Backlog (Cleared) Students Excluded**: {len(zero_backlog_students)}")
            if excluded_absent_incomplete:
                lines.append(f"* **Absent / Incomplete Students Excluded**: {len(excluded_absent_incomplete)}")
            lines.append("")

            facts = [
                f"{header_label}: {min_backlog}",
                f"Students Sharing Minimum: {len(winners)}",
                f"Zero-Backlog (Cleared) Students Excluded: {len(zero_backlog_students)}" if not include_zero else "Zero-Backlog Students Included: True",
                f"Absent / Incomplete Students Excluded: {len(excluded_absent_incomplete)}",
            ]
            for s in page:
                fail_codes = ", ".join(fc["code"] for fc in s["failed_core_subjects"])
                arr_codes = ", ".join(a["code"] for a in s["arrear_attempts"])
                detail_parts = []
                if fail_codes:
                    detail_parts.append(f"Core fails: [{fail_codes}]")
                if arr_codes:
                    detail_parts.append(f"Arrear papers: [{arr_codes}]")
                detail_str = "; ".join(detail_parts) if detail_parts else "No failed subjects or arrears"
                lines.append(
                    f"* **{s['name']}** (`{s['register_no']}`, {s['community']}/{s['gender']}): "
                    f"**{s['total_backlog_count']}** backlog(s) ({detail_str}) — Total: {s['total']}"
                )
                facts.append(
                    f"{s['name']} ({s['register_no']}): {s['total_backlog_count']} backlogs ({detail_str})"
                )

            if len(winners) > plan.offset + len(page):
                lines.append(f"* *...and {len(winners) - (plan.offset + len(page))} more student(s).*")

            return QueryResult(
                operation="arrear_ranking",
                success=True,
                data={
                    "min_backlog_count": min_backlog,
                    "count_sharing_minimum": len(winners),
                    "zero_backlog_excluded_count": 0 if include_zero else len(zero_backlog_students),
                    "absent_or_incomplete_excluded_count": len(excluded_absent_incomplete),
                    "include_zero_backlogs": include_zero,
                    "students": winners,
                },
                summary_markdown="\n".join(lines),
                verified_facts=facts,
                execution_time_ms=0.0,
                methodology=policy_note,
                total_matched=len(winners),
            )

        backlog_students = [s for s in pool if s["total_backlog_count"] > 0]
        backlog_students.sort(
            key=lambda s: (s["total_backlog_count"], s["failed_core_count"], s["arrear_attempt_count"], -s["total"]),
            reverse=True,
        )
        page = backlog_students[plan.offset : plan.offset + plan.limit]

        lines = [
            f"### Students with Most Arrears / Fails ({len(backlog_students)} student(s) matched):",
            "",
        ]
        facts = [f"Total students with arrears/fails: {len(backlog_students)}"]
        if not backlog_students:
            lines.append("No students have fails or arrears in the active selection.")
        else:
            for s in page:
                fail_codes = ", ".join(fc["code"] for fc in s["failed_core_subjects"]) or "None"
                arr_codes = ", ".join(a["code"] for a in s["arrear_attempts"]) or "None"
                lines.append(
                    f"* **{s['name']}** (`{s['register_no']}`, {s['community']}/{s['gender']}): "
                    f"**{s['total_backlog_count']}** total backlog(s) "
                    f"(Core fails: {s['failed_core_count']} [{fail_codes}], Arrear papers: {s['arrear_attempt_count']} [{arr_codes}])"
                )
                facts.append(
                    f"{s['name']} ({s['register_no']}): {s['total_backlog_count']} total backlogs "
                    f"({s['failed_core_count']} core fails, {s['arrear_attempt_count']} arrear attempts)"
                )

        return QueryResult(
            operation="arrear_ranking",
            success=True,
            data=backlog_students,
            summary_markdown="\n".join(lines),
            verified_facts=facts,
            execution_time_ms=0.0,
            methodology="Ranked by total_backlog_count = failed_core_count + prior-semester arrear_attempt_count.",
            total_matched=len(backlog_students),
        )

    def _execute_community_analysis(self, plan: QueryPlan) -> QueryResult:
        """
        Comprehensive community-wise performance & failure analysis across the full eligible dataset.
        Computes per-community averages, min, max, pass %, failure count, total failed subjects,
        average backlog count, and ranks communities without conflating single students with group averages.
        """
        data_pool = self._apply_filters(self.students, plan.filters)
        if not data_pool:
            return QueryResult(
                operation="community_analysis",
                success=True,
                data={},
                summary_markdown="No student records match the specified criteria.",
                verified_facts=["Count: 0"],
                execution_time_ms=0.0,
                total_matched=0,
            )

        grouped: dict[str, list[dict[str, Any]]] = {}
        for s in data_pool:
            comm = str(s.get("community") or "UNKNOWN").strip().upper()
            grouped.setdefault(comm, []).append(s)

        community_rows: list[dict[str, Any]] = []
        for comm, items in grouped.items():
            appeared = [s for s in items if s["has_numeric_mark"]]
            passed = [s for s in items if s["all_core_passed"]]
            with_fails = [s for s in items if s["failed_core_count"] > 0]
            app_totals = [s["total"] for s in appeared]

            if appeared:
                min_marks = min(app_totals)
                max_marks = max(app_totals)
                min_students = [
                    {"name": s["name"], "register_no": s["register_no"], "gender": s["gender"], "total": s["total"]}
                    for s in appeared if s["total"] == min_marks
                ]
            else:
                min_marks = 0
                max_marks = 0
                min_students = []

            avg_marks = round(statistics.mean(app_totals), 2) if app_totals else 0.0
            pass_pct = round((len(passed) / len(appeared)) * 100, 2) if appeared else 0.0
            fail_pct = round((len(with_fails) / len(appeared)) * 100, 2) if appeared else 0.0
            total_failed_subjects = sum(s["failed_core_count"] for s in items)
            avg_backlog = round(statistics.mean(s["total_backlog_count"] for s in items), 2) if items else 0.0

            community_rows.append({
                "community": comm,
                "enrolled": len(items),
                "appeared": len(appeared),
                "passed_all": len(passed),
                "pass_percentage": pass_pct,
                "average_marks": avg_marks,
                "min_marks": min_marks,
                "max_marks": max_marks,
                "min_students": min_students,
                "students_with_failures": len(with_fails),
                "total_failed_subjects": total_failed_subjects,
                "avg_backlog_count": avg_backlog,
                "failure_percentage": fail_pct,
            })

        asc = (plan.order_dir.lower() == "asc")
        focus = (plan.meta or {}).get("focus", "average")
        sort_key = "failure_percentage" if focus == "failure" else ("min_marks" if focus == "minimum" else "average_marks")
        # Put communities with appeared > 0 first when sorting ascending
        community_rows.sort(
            key=lambda r: (r["appeared"] == 0, r[sort_key]) if asc else (r["appeared"] > 0, r[sort_key]),
            reverse=not asc,
        )

        # Assign community rank by average marks descending
        by_avg = sorted(community_rows, key=lambda r: (r["appeared"] > 0, r["average_marks"]), reverse=True)
        for rank_idx, row in enumerate(by_avg, 1):
            row["community_rank_by_avg"] = rank_idx

        highlight_label = (
            "Lowest-Scoring Student(s) in Each Community"
            if focus == "minimum"
            else (
                "Lowest-Performing Community (by Average Marks)"
                if asc and focus != "failure"
                else ("Community-Wise Failure Analysis" if focus == "failure" else "Verified Community Performance Ranking")
            )
        )

        lines = [
            f"### {highlight_label} (Full Eligible Dataset: {len(data_pool)} students):",
            "",
        ]
        if focus == "minimum":
            lines.extend([
                "| Community | Appeared | Min Mark | Lowest Scorer(s) | Avg Marks | Max Mark |",
                "| :--- | :--- | :--- | :--- | :--- | :--- |",
            ])
        else:
            lines.extend([
                "| Comm Rank | Community | Enrolled | Appeared | Avg Marks | Min–Max | Pass % | Students w/ Fails | Total Failed Subj | Avg Backlog | Fail % |",
                "| :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- | :--- |",
            ])

        facts = []
        for row in community_rows:
            if focus == "minimum":
                min_stu_str = (
                    ", ".join(f"{ms['name']} (`{ms['register_no']}`, {ms['gender']})" for ms in row["min_students"])
                    if row["min_students"]
                    else "No appeared students"
                )
                lines.append(
                    f"| **{row['community']}** | {row['appeared']} | **{row['min_marks']}** | "
                    f"{min_stu_str} | {row['average_marks']} | {row['max_marks']} |"
                )
            else:
                lines.append(
                    f"| #{row['community_rank_by_avg']} | **{row['community']}** | {row['enrolled']} | {row['appeared']} | "
                    f"**{row['average_marks']}** | {row['min_marks']}–{row['max_marks']} | **{row['pass_percentage']}%** | "
                    f"{row['students_with_failures']} | {row['total_failed_subjects']} | {row['avg_backlog_count']} | {row['failure_percentage']}% |"
                )
            min_names = ", ".join(f"{ms['name']} ({ms['register_no']})" for ms in row["min_students"]) or "None"
            facts.append(
                f"Community {row['community']} (Rank #{row['community_rank_by_avg']} by avg): "
                f"Enrolled {row['enrolled']}, Appeared {row['appeared']}, Avg {row['average_marks']} "
                f"(Min {row['min_marks']} [{min_names}], Max {row['max_marks']}), Pass {row['pass_percentage']}%, "
                f"Students w/ Fails {row['students_with_failures']} ({row['failure_percentage']}%), "
                f"Total Failed Subjects {row['total_failed_subjects']}, Avg Backlogs {row['avg_backlog_count']}"
            )

        appeared_comms = [r for r in community_rows if r["appeared"] > 0]
        lowest_comm = min(appeared_comms, key=lambda r: r["average_marks"]) if appeared_comms else None
        if asc and lowest_comm:
            lines.insert(
                2,
                f"**Lowest-performing community by average marks**: **{lowest_comm['community']}** "
                f"(Average: **{lowest_comm['average_marks']}**, Appeared: {lowest_comm['appeared']}, "
                f"Pass %: {lowest_comm['pass_percentage']}%, Min–Max: {lowest_comm['min_marks']}–{lowest_comm['max_marks']}).\n"
            )
        small_comms = [r["community"] for r in appeared_comms if r["appeared"] < 3]
        if small_comms:
            facts.append(
                f"Sample size note: Communities {', '.join(small_comms)} have fewer than 3 appeared students; interpret single/small-cohort averages cautiously."
            )

        return QueryResult(
            operation="community_analysis",
            success=True,
            data={"communities": community_rows, "lowest_by_average": lowest_comm},
            summary_markdown="\n".join(lines),
            verified_facts=facts,
            execution_time_ms=0.0,
            methodology="Community averages, min/max, pass %, and failure % are calculated over appeared students in each community across the full eligible dataset.",
            total_matched=len(data_pool),
        )

    def _execute_filtering(self, plan: QueryPlan) -> QueryResult:
        """Default filter operation."""
        return self._execute_conditional(plan)
