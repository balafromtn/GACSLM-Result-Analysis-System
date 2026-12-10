"""
report_generator.py — Faculty Academic Intelligence HTML Report Generator.

Reuses AcademicDataStore and AcademicQueryEngine so every metric in the 7-section
visual report reconciles 100% with the chatbot and Excel export.
"""

import json
import os
import statistics
from typing import Any
from jinja2 import Environment, FileSystemLoader

try:
    from intelligence.data_store import AcademicDataStore
    from intelligence.engine import AcademicQueryEngine, QueryPlan
except ImportError:
    from backend.intelligence.data_store import AcademicDataStore
    from backend.intelligence.engine import AcademicQueryEngine, QueryPlan


def _compute_gender_cohort(
    students: list[dict[str, Any]],
    core_codes: list[str],
    code_to_title: dict[str, str],
) -> tuple[dict[str, Any], dict[str, dict[str, float]]]:
    enrolled = len(students)
    if enrolled == 0:
        empty_stats = {
            "enrolled": 0,
            "appeared": 0,
            "passed_all": 0,
            "failed": 0,
            "absent": 0,
            "pass_percentage": 0.0,
            "average_total": 0.0,
            "min_total": 0,
            "max_total": 0,
            "topper": "—",
            "topper_total": 0,
        }
        return empty_stats, {c: {"avg": 0.0, "pass_pct": 0.0} for c in core_codes}

    appeared = [s for s in students if s["has_numeric_mark"]]
    passed = [s for s in students if s["all_core_passed"]]
    failed = [s for s in students if s["failed_core_count"] > 0]
    absent = [s for s in students if s["absent_core_count"] > 0]
    totals = [s["total"] for s in appeared]
    topper = max(appeared, key=lambda s: s["total"]) if appeared else students[0]

    stats = {
        "enrolled": enrolled,
        "appeared": len(appeared),
        "passed_all": len(passed),
        "failed": len(failed),
        "absent": len(absent),
        "pass_percentage": round((len(passed) / len(appeared)) * 100, 2) if appeared else 0.0,
        "average_total": round(statistics.mean(totals), 2) if totals else 0.0,
        "min_total": min(totals) if totals else 0,
        "max_total": max(totals) if totals else 0,
        "topper": topper["name"] if appeared else "—",
        "topper_total": topper["total"] if appeared else 0,
    }

    subj_metrics: dict[str, dict[str, float]] = {}
    for code in core_codes:
        marks: list[int] = []
        att_cnt = 0
        pass_cnt = 0
        for s in students:
            raw_m = s["marks"].get(code, "-")
            if raw_m in ("-", "", None):
                continue
            if str(raw_m).upper() in ("AA", "ABSENT", "AB"):
                att_cnt += 1
                continue
            try:
                m_val = int(raw_m)
                marks.append(m_val)
                att_cnt += 1
                if not any(fc["code"] == code for fc in s["failed_core_subjects"]):
                    pass_cnt += 1
            except (ValueError, TypeError):
                pass
        subj_metrics[code] = {
            "title": code_to_title.get(code, code),
            "avg": round(statistics.mean(marks), 2) if marks else 0.0,
            "pass_pct": round((pass_cnt / att_cnt) * 100, 2) if att_cnt > 0 else 0.0,
        }

    return stats, subj_metrics


def generate_report_html(scraped_results: list[dict]) -> str:
    """Render the 7-section Faculty Academic Intelligence HTML report."""
    if not scraped_results:
        return "<h1>No data available</h1>"

    store = AcademicDataStore(scraped_results)
    engine = AcademicQueryEngine(scraped_results, store=store)
    schema = store.schema
    students = store.students
    core_codes = sorted(schema.core_subjects.keys())
    arrear_codes = sorted(schema.arrear_subjects.keys())
    code_to_title = {**schema.arrear_subjects, **schema.core_subjects}

    agg_res = engine.execute(QueryPlan(operation="aggregation")).data or {}
    dist_res = engine.execute(QueryPlan(operation="distribution")).data or {}
    sem_res = engine.execute(QueryPlan(operation="semester_comparison")).data or {}
    comm_res = engine.execute(QueryPlan(operation="community_analysis")).data or {}

    # ── 01. Academic Overview ───────────────────────────────────────────
    records_available = len([
        s for s in students
        if (s["passed_core_count"] + s["failed_core_count"] + s["absent_core_count"] + s["incomplete_core_count"]) > 0
    ])
    absent_any_students = [s for s in students if s["absent_core_count"] > 0]
    attention_students = [
        s for s in students
        if s["failed_core_count"] > 0 or s["absent_core_count"] > 0 or s["has_incomplete_result"]
    ]
    top_scored = [s for s in students if s["rank"] == 1 and s["has_numeric_mark"]]
    topper_names = ", ".join(s["name"] for s in top_scored) if top_scored else "—"
    topper_total = top_scored[0]["total"] if top_scored else 0

    overview = {
        "total_enrolled": agg_res.get("total_students", len(students)),
        "records_available": records_available,
        "appeared": agg_res.get("appeared_students", 0),
        "passed_all": agg_res.get("passed_students", 0),
        "failed": agg_res.get("failed_students", 0),
        "fully_absent": agg_res.get("fully_absent_students", 0),
        "partially_absent": agg_res.get("partially_absent_only_students", 0),
        "absent_any": len(absent_any_students),
        "incomplete": agg_res.get("incomplete_result_students", 0),
        "pass_percentage": agg_res.get("pass_percentage", 0.0),
        "enrolled_pass_percentage": agg_res.get("enrolled_pass_percentage", 0.0),
        "attention_count": len(attention_students),
        "average_total": agg_res.get("average_total", 0.0),
        "median_total": agg_res.get("median_total", 0.0),
        "topper_names": topper_names,
        "topper_total": topper_total,
        "core_subject_count": len(core_codes),
        "distribution_bands": dist_res,
    }

    # ── 02. Subject-wise Performance ────────────────────────────────────
    core_subject_rows = [
        store.subject_stats[c] for c in core_codes if c in store.subject_stats
    ]
    core_subject_rows.sort(key=lambda r: (r["pass_percentage"], r["avg_marks"]))

    # ── 03. Student Performance ─────────────────────────────────────────
    student_rows = []
    for s in students:
        if not s["has_numeric_mark"] and s["absent_core_count"] > 0 and not s["has_incomplete_result"]:
            status = "ABSENT"
        elif s["all_core_passed"]:
            status = "PASSED"
        elif s["failed_core_count"] > 0:
            status = "FAILED"
        elif s["has_incomplete_result"]:
            status = "INCOMPLETE"
        elif s["absent_core_count"] > 0:
            status = "ABSENT_PARTIAL"
        else:
            status = "UNAVAILABLE"

        student_rows.append({
            "rank": s["rank"],
            "name": s["name"],
            "reg": s["register_no"],
            "gender": s["gender"],
            "community": s["community"],
            "marks": s["marks"],
            "total": s["total"],
            "arrear_total": s["arrear_total"],
            "overall_total": s["overall_total"],
            "status": status,
            "all_core_passed": s["all_core_passed"],
            "has_numeric_mark": s["has_numeric_mark"],
            "failed_core_count": s["failed_core_count"],
            "absent_core_count": s["absent_core_count"],
            "failed_codes": [fc["code"] for fc in s["failed_core_subjects"]],
            "absent_codes": [ac["code"] for ac in s["absent_core_subjects"]],
            "arrear_attempts": s["arrear_attempts"],
        })

    # ── 04. Students Requiring Attention ────────────────────────────────
    multiple_failures = [s for s in students if s["failed_core_count"] >= 2]
    repeated_backlogs = [
        s for s in students
        if (s["failed_core_count"] > 0 and s["arrear_attempt_count"] > 0)
        or s["failed_arrear_count"] > 0
        or s["arrear_attempt_count"] >= 2
    ]
    weak_subjects = [
        st for st in core_subject_rows
        if st["attempted"] > 0 and (st["pass_percentage"] < 75.0 or st["failed"] > 0)
    ]
    if not weak_subjects and core_subject_rows:
        weak_subjects = core_subject_rows[:2]

    fully_absent_list = [
        {"name": s["name"], "reg": s["register_no"], "community": s["community"], "gender": s["gender"]}
        for s in students if not s["has_numeric_mark"] and s["absent_core_count"] > 0
    ]
    partial_absent_list = [
        {
            "name": s["name"],
            "reg": s["register_no"],
            "community": s["community"],
            "gender": s["gender"],
            "absent_codes": [ac["code"] for ac in s["absent_core_subjects"]],
        }
        for s in students if s["has_numeric_mark"] and s["absent_core_count"] > 0
    ]

    attention_rows = []
    for s in sorted(
        attention_students,
        key=lambda x: (x["failed_core_count"], x["absent_core_count"], x["arrear_attempt_count"], -x["total"]),
        reverse=True,
    ):
        tags = []
        if s["failed_core_count"] >= 2:
            tags.append(f"Multiple Failures ({s['failed_core_count']})")
        elif s["failed_core_count"] == 1:
            tags.append("Single Core Failure")
        if s["arrear_attempt_count"] > 0 and s["failed_core_count"] > 0:
            tags.append("Repeated Backlog")
        if not s["has_numeric_mark"] and s["absent_core_count"] > 0:
            tags.append("Fully Absent")
        elif s["absent_core_count"] > 0:
            tags.append(f"Partial Absent ({s['absent_core_count']})")
        if s["has_incomplete_result"]:
            tags.append("Incomplete Result")

        attention_rows.append({
            "name": s["name"],
            "reg": s["register_no"],
            "gender": s["gender"],
            "community": s["community"],
            "total": s["total"],
            "tags": tags,
            "failed_detail": [f"{fc['code']} ({fc['marks']})" for fc in s["failed_core_subjects"]],
            "absent_codes": [ac["code"] for ac in s["absent_core_subjects"]],
            "arrear_count": s["arrear_attempt_count"],
        })

    attention_data = {
        "multiple_failures_count": len(multiple_failures),
        "repeated_backlogs_count": len(repeated_backlogs),
        "weak_subjects": weak_subjects[:5],
        "fully_absent": fully_absent_list,
        "partially_absent": partial_absent_list,
        "rows": attention_rows,
    }

    # ── 05. Arrear Analysis ─────────────────────────────────────────────
    arrear_subject_rows = [
        store.subject_stats[c] for c in arrear_codes if c in store.subject_stats
    ]
    total_arr_attempts = sum(r["attempted"] for r in arrear_subject_rows)
    total_arr_cleared = sum(r["passed"] for r in arrear_subject_rows)
    total_arr_uncleared = sum(r["failed"] for r in arrear_subject_rows)
    total_arr_absent = sum(r["absent"] for r in arrear_subject_rows)
    arr_clear_rate = round((total_arr_cleared / total_arr_attempts) * 100, 2) if total_arr_attempts > 0 else 0.0

    student_arrear_rows = []
    for s in students:
        if s["arrear_attempts"]:
            cleared_cnt = len([a for a in s["arrear_attempts"] if a["result"] == "PASS"])
            uncleared_cnt = len([a for a in s["arrear_attempts"] if a["result"] not in ("PASS", "AA", "ABSENT", "AB")])
            student_arrear_rows.append({
                "name": s["name"],
                "reg": s["register_no"],
                "community": s["community"],
                "gender": s["gender"],
                "attempts": s["arrear_attempts"],
                "cleared": cleared_cnt,
                "uncleared": uncleared_cnt,
                "arrear_total": s["arrear_total"],
            })

    sem_breakdown = sorted(
        store.semester_stats.values(),
        key=lambda x: x["semester_int"],
    )

    arrears_data = {
        "students_with_arrears": len(student_arrear_rows),
        "total_attempts": total_arr_attempts,
        "cleared_count": total_arr_cleared,
        "uncleared_count": total_arr_uncleared,
        "absent_count": total_arr_absent,
        "clear_rate": arr_clear_rate,
        "core_pass_rate": sem_res.get("core_pass_rate", 0.0),
        "subject_distribution": arrear_subject_rows,
        "student_arrears": student_arrear_rows,
        "semester_breakdown": sem_breakdown,
    }

    # ── 06. Demographic Analysis ────────────────────────────────────────
    males = [s for s in students if s["gender"].lower() in ("male", "m")]
    females = [s for s in students if s["gender"].lower() in ("female", "f")]
    other_gender = [s for s in students if s["gender"].lower() not in ("male", "m", "female", "f")]

    male_stats, male_subj = _compute_gender_cohort(males, core_codes, code_to_title)
    female_stats, female_subj = _compute_gender_cohort(females, core_codes, code_to_title)

    gender_subject_comparison = [
        {
            "code": c,
            "title": code_to_title.get(c, c),
            "male_avg": male_subj[c]["avg"],
            "female_avg": female_subj[c]["avg"],
            "male_pass_pct": male_subj[c]["pass_pct"],
            "female_pass_pct": female_subj[c]["pass_pct"],
        }
        for c in core_codes
    ]

    community_rows = comm_res.get("communities", [])
    small_comms = [
        f"{r['community']} (n={r['appeared']})"
        for r in community_rows
        if r["appeared"] < 5
    ]

    gender_disclosure = (
        f"Cohort sizes: {male_stats['enrolled']} Boys ({male_stats['appeared']} appeared) vs "
        f"{female_stats['enrolled']} Girls ({female_stats['appeared']} appeared)."
    )
    if min(male_stats["appeared"], female_stats["appeared"]) < 10 or (
        min(male_stats["appeared"], female_stats["appeared"]) > 0
        and max(male_stats["appeared"], female_stats["appeared"]) >= 2 * min(male_stats["appeared"], female_stats["appeared"])
    ):
        gender_disclosure += " Group sizes are small or uneven; treat comparisons as descriptive rather than inferential."

    community_disclosure = (
        f"Aggregate statistics across {len(community_rows)} community group(s). "
        + (f"Small sample caution (<5 appeared): {', '.join(small_comms)}." if small_comms else "All cohorts have >= 5 appeared students.")
    )

    demographics_data = {
        "male_stats": male_stats,
        "female_stats": female_stats,
        "other_count": len(other_gender),
        "gender_subject_comparison": gender_subject_comparison,
        "gender_disclosure": gender_disclosure,
        "communities": community_rows,
        "community_disclosure": community_disclosure,
    }

    # ── 07. Faculty Insights & Recommendations ──────────────────────────
    observations = []
    observations.append({
        "title": "Batch Pass Performance",
        "metric": f"{overview['pass_percentage']}%",
        "detail": (
            f"{overview['passed_all']} of {overview['appeared']} appeared students cleared all "
            f"{len(core_codes)} core papers (class avg total: {overview['average_total']}, topper(s): "
            f"{overview['topper_names']} with {overview['topper_total']} marks)."
        ),
    })

    if core_subject_rows:
        weakest = core_subject_rows[0]
        strongest = core_subject_rows[-1]
        observations.append({
            "title": "Subject Performance Gap",
            "metric": f"{strongest['pass_percentage']}% vs {weakest['pass_percentage']}%",
            "detail": (
                f"Strongest: {strongest['code']} ({strongest['title']}) at {strongest['pass_percentage']}% pass (avg {strongest['avg_marks']}). "
                f"Weakest: {weakest['code']} ({weakest['title']}) at {weakest['pass_percentage']}% pass ({weakest['failed']} failed, avg {weakest['avg_marks']})."
            ),
        })

    if male_stats["appeared"] > 0 and female_stats["appeared"] > 0:
        observations.append({
            "title": "Gender Comparison Snapshot",
            "metric": f"M {male_stats['pass_percentage']}% | F {female_stats['pass_percentage']}%",
            "detail": (
                f"Boys averaged {male_stats['average_total']} marks ({male_stats['passed_all']}/{male_stats['appeared']} passed); "
                f"Girls averaged {female_stats['average_total']} marks ({female_stats['passed_all']}/{female_stats['appeared']} passed). {gender_disclosure}"
            ),
        })

    if len(community_rows) >= 2:
        appeared_comms = [c for c in community_rows if c["appeared"] > 0]
        if len(appeared_comms) >= 2:
            top_c = max(appeared_comms, key=lambda c: c["average_marks"])
            low_c = min(appeared_comms, key=lambda c: c["average_marks"])
            observations.append({
                "title": "Community Aggregate Spread",
                "metric": f"{top_c['community']} ({top_c['average_marks']}) vs {low_c['community']} ({low_c['average_marks']})",
                "detail": (
                    f"Highest community average: {top_c['community']} ({top_c['average_marks']} marks, n={top_c['appeared']}); "
                    f"Lowest: {low_c['community']} ({low_c['average_marks']} marks, n={low_c['appeared']}). {community_disclosure}"
                ),
            })

    interventions = []
    for st in core_subject_rows:
        if st["failed"] > 0 or st["pass_percentage"] < 80.0:
            priority = "HIGH" if st["pass_percentage"] < 70.0 or st["failed"] >= 3 else "MEDIUM"
            interventions.append({
                "code": st["code"],
                "title": st["title"],
                "pass_percentage": st["pass_percentage"],
                "failed": st["failed"],
                "absent": st["absent"],
                "avg_marks": st["avg_marks"],
                "priority": priority,
                "rationale": f"{st['failed']} failure(s), {st['absent']} absence(s), avg {st['avg_marks']}/100.",
            })

    actions = []
    if interventions:
        subj_codes_str = ", ".join(item["code"] for item in interventions[:3])
        actions.append({
            "category": "Subject Remediation",
            "target_group": subj_codes_str,
            "action": f"Schedule focused remedial sessions and practice tests for {subj_codes_str}, targeting core failure concepts.",
        })
    if multiple_failures or repeated_backlogs:
        actions.append({
            "category": "Mentoring & Arrear Clearance",
            "target_group": f"{len(multiple_failures)} multi-fail / {len(repeated_backlogs)} repeated-backlog student(s)",
            "action": "Assign faculty mentors for bi-weekly study plans prioritizing uncleared core papers before adding new arrear loads.",
        })
    if fully_absent_list or partial_absent_list:
        actions.append({
            "category": "Attendance Follow-up",
            "target_group": f"{len(fully_absent_list)} full / {len(partial_absent_list)} partial absent",
            "action": "Verify medical or administrative causes for missed papers and notify eligible students about supplementary exam registration.",
        })
    if not actions:
        actions.append({
            "category": "Continuous Enrichment",
            "target_group": "All Core Papers",
            "action": "All students cleared core subjects; continue advanced problem-solving workshops and competitive readiness sessions.",
        })

    report_payload = {
        "degree_branch": schema.degree_branch,
        "exam_month_year": schema.exam_month_year,
        "current_semester": schema.current_semester_str or "N/A",
        "core_codes": core_codes,
        "arrear_codes": arrear_codes,
        "code_to_title": code_to_title,
        "overview": overview,
        "subjects": core_subject_rows,
        "students": {
            "passed_all_count": overview["passed_all"],
            "with_failures_count": overview["failed"],
            "with_absences_count": overview["absent_any"],
            "rows": student_rows,
        },
        "attention": attention_data,
        "arrears": arrears_data,
        "demographics": demographics_data,
        "insights": {
            "observations": observations,
            "interventions": interventions,
            "actions": actions,
        },
    }

    templates_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "templates")
    env = Environment(loader=FileSystemLoader(templates_dir))
    template = env.get_template("report.html")

    return template.render(
        degree_branch=schema.degree_branch,
        exam_month_year=schema.exam_month_year,
        current_semester=schema.current_semester_str or "N/A",
        report_json=json.dumps(report_payload),
    )
