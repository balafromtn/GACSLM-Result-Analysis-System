"""
test_hybrid_engine.py — Comprehensive test suite for the Generic Hybrid Academic Data Intelligence Engine.
"""

import copy
import sys
import os
import asyncio
from unittest.mock import MagicMock, patch
import httpx

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(PROJECT_ROOT, "backend")
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from intelligence.schema import AcademicSchema
from intelligence.engine import AcademicQueryEngine, QueryPlan, FilterCondition
from intelligence.planner import QueryPlanner
from intelligence.memory import ConversationMemory, compute_dataset_version
from intelligence.dispatcher import HybridIntelligenceDispatcher


def build_mock_dataset():
    """Create a realistic academic dataset with 8 students, ties, absent students, arrears, and multiple subjects."""
    return [
        {
            "name": "BALAJI M",
            "register_no": "24UCS250904",
            "gender": "Male",
            "community": "BC",
            "degree_branch": "B.Sc. - Computer Science",
            "exam_month_year": "APR 2026",
            "subjects": [
                {"semester": "IV", "code": "23UCS07", "title": "Java Programming", "total": "90", "result": "PASS"},
                {"semester": "IV", "code": "23ASTM2", "title": "Mathematical Statistics - II", "total": "80", "result": "PASS"},
                {"semester": "IV", "code": "23FEL04", "title": "Foundation English - IV", "total": "85", "result": "PASS"},
                {"semester": "II", "code": "23UCS03", "title": "C++ Programming", "total": "60", "result": "PASS"},
            ]
        },
        {
            "name": "PRIYA S",
            "register_no": "24UCS250915",
            "gender": "Female",
            "community": "MBC",
            "degree_branch": "B.Sc. - Computer Science",
            "exam_month_year": "APR 2026",
            "subjects": [
                {"semester": "IV", "code": "23UCS07", "title": "Java Programming", "total": "95", "result": "PASS"},
                {"semester": "IV", "code": "23ASTM2", "title": "Mathematical Statistics - II", "total": "80", "result": "PASS"},
                {"semester": "IV", "code": "23FEL04", "title": "Foundation English - IV", "total": "80", "result": "PASS"},
            ]
        },
        {
            "name": "KAVIN R",
            "register_no": "24UCS250908",
            "gender": "Male",
            "community": "BC",
            "degree_branch": "B.Sc. - Computer Science",
            "exam_month_year": "APR 2026",
            "subjects": [
                {"semester": "IV", "code": "23UCS07", "title": "Java Programming", "total": "90", "result": "PASS"},
                {"semester": "IV", "code": "23ASTM2", "title": "Mathematical Statistics - II", "total": "80", "result": "PASS"},
                {"semester": "IV", "code": "23FEL04", "title": "Foundation English - IV", "total": "85", "result": "PASS"},
            ]
        },
        {
            "name": "SNEHA K",
            "register_no": "24UCS250920",
            "gender": "Female",
            "community": "SC",
            "degree_branch": "B.Sc. - Computer Science",
            "exam_month_year": "APR 2026",
            "subjects": [
                {"semester": "IV", "code": "23UCS07", "title": "Java Programming", "total": "45", "result": "PASS"},
                {"semester": "IV", "code": "23ASTM2", "title": "Mathematical Statistics - II", "total": "28", "result": "RA"},
                {"semester": "IV", "code": "23FEL04", "title": "Foundation English - IV", "total": "50", "result": "PASS"},
            ]
        },
        {
            "name": "DINESH V",
            "register_no": "24UCS250905",
            "gender": "Male",
            "community": "MBC",
            "degree_branch": "B.Sc. - Computer Science",
            "exam_month_year": "APR 2026",
            "subjects": [
                {"semester": "IV", "code": "23UCS07", "title": "Java Programming", "total": "32", "result": "RA"},
                {"semester": "IV", "code": "23ASTM2", "title": "Mathematical Statistics - II", "total": "20", "result": "RA"},
                {"semester": "IV", "code": "23FEL04", "title": "Foundation English - IV", "total": "35", "result": "RA"},
            ]
        },
        {
            "name": "ANITHA M",
            "register_no": "24UCS250902",
            "gender": "Female",
            "community": "BC",
            "degree_branch": "B.Sc. - Computer Science",
            "exam_month_year": "APR 2026",
            "subjects": [
                {"semester": "IV", "code": "23UCS07", "title": "Java Programming", "total": "65", "result": "PASS"},
                {"semester": "IV", "code": "23ASTM2", "title": "Mathematical Statistics - II", "total": "55", "result": "PASS"},
                {"semester": "IV", "code": "23FEL04", "title": "Foundation English - IV", "total": "70", "result": "PASS"},
            ]
        },
        {
            "name": "PRAVEEN S",
            "register_no": "24UCS250914",
            "gender": "Male",
            "community": "SC",
            "degree_branch": "B.Sc. - Computer Science",
            "exam_month_year": "APR 2026",
            "subjects": [
                {"semester": "IV", "code": "23UCS07", "title": "Java Programming", "total": "AA", "result": "ABSENT"},
                {"semester": "IV", "code": "23ASTM2", "title": "Mathematical Statistics - II", "total": "42", "result": "PASS"},
                {"semester": "IV", "code": "23FEL04", "title": "Foundation English - IV", "total": "58", "result": "PASS"},
            ]
        },
        {
            "name": "VIKRAM T",
            "register_no": "24UCS250925",
            "gender": "Male",
            "community": "ST",
            "degree_branch": "B.Sc. - Computer Science",
            "exam_month_year": "APR 2026",
            "subjects": [
                {"semester": "IV", "code": "23UCS07", "title": "Java Programming", "total": "AA", "result": "ABSENT"},
                {"semester": "IV", "code": "23ASTM2", "title": "Mathematical Statistics - II", "total": "AA", "result": "ABSENT"},
                {"semester": "IV", "code": "23FEL04", "title": "Foundation English - IV", "total": "AA", "result": "ABSENT"},
            ]
        }
    ]


async def run_tests():
    dataset = build_mock_dataset()
    print("=== 1. Testing Schema Discovery ===")
    schema = AcademicSchema(dataset)
    meta = schema.to_metadata_dict()
    print(f"Degree: {meta['degree_branch']}, Semester: {meta['current_semester']}")
    print(f"Core Subjects: {[s['code'] for s in meta['core_subjects']]}")
    print(f"Arrear Subjects: {[s['code'] for s in meta['arrear_subjects']]}")
    assert "23UCS07" in schema.core_subjects
    assert "23UCS03" in schema.arrear_subjects
    assert schema.resolve_subject("java") == "23UCS07"
    assert schema.resolve_subject("statistics") == "23ASTM2"
    print("Schema discovery: PASS\n")

    print("=== 2. Testing Query Engine (Deterministic Python) ===")
    engine = AcademicQueryEngine(dataset)
    assert len(engine.students) == 8

    # Test 2.1: Tied Topper Handling
    # BALAJI M (90+80+85 = 255) and KAVIN R (90+80+85 = 255) and PRIYA S (95+80+80 = 255) are ALL TIED for Rank 1 with 255 marks!
    plan_topper = QueryPlan(operation="ranking", limit=1, meta={"topper_only": True})
    res_topper = engine.execute(plan_topper)
    print("Topper Result Summary:\n" + res_topper.summary_markdown)
    assert len(res_topper.data) == 3  # Balaji, Priya, Kavin all tied at 255
    assert res_topper.data[0]["total"] == 255
    print("Tied Topper Test: PASS\n")

    # Test 2.2: Subject Topper
    plan_subj_topper = QueryPlan(operation="ranking", subject_code="23UCS07")
    res_subj_topper = engine.execute(plan_subj_topper)
    print("Subject Topper (Java):\n" + res_subj_topper.summary_markdown)
    assert res_subj_topper.data[0]["name"] == "PRIYA S"
    assert res_subj_topper.data[0]["subject_score"] == 95
    print("Subject Topper Test: PASS\n")

    # Test 2.3: Female Topper (Filter + Ranking)
    plan_f_topper = QueryPlan(
        operation="ranking",
        filters=[FilterCondition(field="gender", op="==", val="Female")],
        limit=1,
        meta={"topper_only": True}
    )
    res_f_topper = engine.execute(plan_f_topper)
    print("Female Topper:\n" + res_f_topper.summary_markdown)
    assert res_f_topper.data[0]["name"] == "PRIYA S"
    print("Female Topper Test: PASS\n")

    # Test 2.4: Overall Aggregation (Pass %, Counts)
    plan_agg = QueryPlan(operation="aggregation")
    res_agg = engine.execute(plan_agg)
    print("Class Aggregation:\n" + res_agg.summary_markdown)
    # Total enrolled: 8. Fully absent: 1 (VIKRAM T). Appeared: 7.
    # Passed all core: BALAJI M, PRIYA S, KAVIN R, ANITHA M = 4 passed out of 7 appeared = 57.14%
    assert res_agg.data["total_students"] == 8
    assert res_agg.data["appeared_students"] == 7
    assert res_agg.data["passed_students"] == 4
    assert res_agg.data["pass_percentage"] == 57.14
    print("Overall Aggregation Test: PASS\n")

    # Test 2.5: Multi-condition / Conditional Analysis (Failing in > 2 subjects)
    plan_cond = QueryPlan(
        operation="conditional",
        filters=[FilterCondition(field="failed_core_count", op=">=", val=3)]
    )
    res_cond = engine.execute(plan_cond)
    print("Failing in >= 3 subjects:\n" + res_cond.summary_markdown)
    assert len(res_cond.data) == 1
    assert res_cond.data[0]["name"] == "DINESH V"
    print("Conditional Filter Test: PASS\n")

    # Test 2.6: Gender Comparison
    plan_cmp = QueryPlan(operation="comparison", target="gender")
    res_cmp = engine.execute(plan_cmp)
    print("Gender Comparison:\n" + res_cmp.summary_markdown)
    assert "male" in res_cmp.data and "female" in res_cmp.data
    print("Gender Comparison Test: PASS\n")

    # Test 2.7: Performance Distribution Bands
    plan_dist = QueryPlan(operation="distribution")
    res_dist = engine.execute(plan_dist)
    print("Distribution Bands:\n" + res_dist.summary_markdown)
    assert "Distinction (>= 75%)" in res_dist.data
    print("Distribution Test: PASS\n")

    # Test 2.8: Semester & Backlog Comparison
    plan_sem = QueryPlan(operation="semester_comparison")
    res_sem = engine.execute(plan_sem)
    print("Semester Comparison:\n" + res_sem.summary_markdown)
    assert res_sem.data["students_with_arrears"] == 1  # Balaji M has 23UCS03
    print("Semester Comparison Test: PASS\n")

    print("=== 3. Testing Conversation Memory & Follow-up Resolution ===")
    memory = ConversationMemory()
    planner = QueryPlanner()

    # Step 1: User asks topper
    q1 = "Who is the class topper?"
    plan1, is_dir1, intent1 = planner.plan_query(q1, schema, memory)
    res1 = engine.execute(plan1)
    memory.record_turn(q1, res1.summary_markdown, query_type=intent1)
    print(f"Q1: '{q1}' -> Planned: {intent1}, DirectPath: {is_dir1}")

    # Step 2: Follow-up "What about the girls?"
    q2 = "What about the girls?"
    resolved_q2, hints2 = memory.resolve_follow_up(q2, schema)
    print(f"Q2: '{q2}' -> Resolved: '{resolved_q2}', Hints: {hints2}")
    plan2, is_dir2, intent2 = planner.plan_query(q2, schema, memory)
    res2 = engine.execute(plan2)
    print("Resolved Q2 Result:\n" + res2.summary_markdown)
    assert any(f.field == "gender" and f.val == "Female" for f in plan2.filters)
    print("Memory follow-up resolution: PASS\n")

    print("=== 4. Testing Hybrid Dispatcher (Path A - Direct Execution) ===")
    dispatcher = HybridIntelligenceDispatcher(dataset, memory=memory)

    queries_to_test = [
        "Who is the class topper?",
        "What is the pass percentage?",
        "Who failed in more than 2 subjects?",
        "Who is the topper in Java?",
        "Tell me about BALAJI M",
        "Compare boys and girls performance",
        "Show performance distribution"
    ]

    for q in queries_to_test:
        out = await dispatcher.process_query(q)
        print(f"Query: '{q}'")
        print(f"  Path: {out['path']}, Latency: {out['latency_ms']['total']}ms, Tokens: {out['tokens_consumed']}")
        assert out["path"] == "path_a_direct"
        assert out["tokens_consumed"] == 0
        assert out["latency_ms"]["total"] < 50.0  # Should be virtually instantaneous!

    print("\nAll Direct Path A queries executed in < 50ms with 0 LLM tokens: PASS\n")

    print("=== 5. Testing Path B (Ollama /api/chat, No Thinking Leakage, Real Tokens) ===")

    # 5.1 URL normalization across localhost /v1, trailing slash, and Cloudflare tunnel /api/chat
    for base_url in [
        "http://localhost:11434/v1",
        "http://localhost:11434/v1/",
        "http://localhost:11434",
        "https://demo.trycloudflare.com/api/chat/",
        "https://demo.trycloudflare.com/v1/chat/completions",
    ]:
        d_url = HybridIntelligenceDispatcher(dataset, llm_api_base=base_url)
        built = d_url._build_chat_endpoint()
        assert built.endswith("/api/chat"), f"Unexpected endpoint for {base_url}: {built}"
        assert "/v1/api/chat" not in built, f"Double path in endpoint: {built}"

    # 5.2 Mocked Ollama /api/chat with both content and thinking + real token counts
    captured_calls = []

    def make_mock_response(payload_dict):
        resp = MagicMock()
        resp.raise_for_status = MagicMock()
        resp.json = MagicMock(return_value=payload_dict)
        return resp

    async def fake_post_with_content(url, json=None, headers=None, **kwargs):
        captured_calls.append({"url": url, "json": json, "headers": headers})
        return make_mock_response({
            "message": {
                "role": "assistant",
                "content": "<think>hidden inline thought</think>Focus on **23ASTM2** remediation sessions to lift the **57.14%** pass rate.",
                "thinking": "Internal reasoning trace that must NEVER be exposed.",
            },
            "prompt_eval_count": 142,
            "eval_count": 58,
        })

    d_path_b = HybridIntelligenceDispatcher(dataset, llm_api_base="http://localhost:11434/v1")
    with patch("httpx.AsyncClient.post", side_effect=fake_post_with_content):
        out_b = await d_path_b.process_query(
            "What are your recommendations to improve the pass percentage of this class?"
        )

    assert out_b["path"] == "path_b_llm"
    assert len(captured_calls) == 1
    sent_url = captured_calls[0]["url"]
    sent_payload = captured_calls[0]["json"]
    assert sent_url == "http://localhost:11434/api/chat", f"Unexpected URL: {sent_url}"
    assert sent_payload["think"] is False
    assert sent_payload["stream"] is False
    assert sent_payload["options"]["num_predict"] == 350
    assert sent_payload["options"]["temperature"] == 0.1
    assert "Thinking Process" not in sent_payload["messages"][0]["content"]
    assert "VERIFIED FACTS" in sent_payload["messages"][0]["content"]
    assert "Internal reasoning trace" not in out_b["answer"]
    assert "<think>" not in out_b["answer"]
    assert "57.14%" in out_b["answer"]
    assert out_b["input_tokens"] == 142
    assert out_b["output_tokens"] == 58
    assert out_b["tokens_consumed"] == 200
    print("Mocked /api/chat payload, anti-leakage, and real token reporting: PASS")

    # 5.3 Empty content + non-empty thinking must fall back to verified summary_markdown
    async def fake_post_empty_content(url, json=None, headers=None, **kwargs):
        return make_mock_response({
            "message": {
                "role": "assistant",
                "content": "",
                "thinking": "Thinking Process: 1. Look at the numbers...",
            },
            "prompt_eval_count": 120,
            "eval_count": 350,
        })

    with patch("httpx.AsyncClient.post", side_effect=fake_post_empty_content):
        out_empty = await d_path_b.process_query(
            "What are your recommendations to improve the pass percentage of this class?"
        )

    assert out_empty["path"] == "path_b_llm"
    assert "Thinking Process" not in out_empty["answer"]
    assert "Verified Class Performance Overview" in out_empty["answer"]
    assert "57.14%" in out_empty["answer"]
    assert out_empty["tokens_consumed"] == 470
    print("Empty content + thinking fallback to verified summary: PASS")

    # 5.4 Network/timeout failure must fall back cleanly to verified summary_markdown
    async def fake_post_timeout(url, json=None, headers=None, **kwargs):
        raise httpx.ReadTimeout("Simulated Ollama timeout")

    with patch("httpx.AsyncClient.post", side_effect=fake_post_timeout):
        out_timeout = await d_path_b.process_query(
            "What are your recommendations to improve the pass percentage of this class?"
        )

    assert out_timeout["path"] == "path_b_llm"
    assert "Verified Class Performance Overview" in out_timeout["answer"]
    assert out_timeout["tokens_consumed"] == 0
    print("Ollama timeout fallback: PASS\n")

    print("=== 6. Testing Multi-Turn Structured Memory, Evaluative Follow-Ups & Dataset Invalidation ===")

    # 6.1 Gender comparison -> evaluative follow-up ("So tell who performed well in the exam?")
    mem_multi = ConversationMemory()
    disp_multi = HybridIntelligenceDispatcher(dataset, memory=mem_multi)

    out_cmp = await disp_multi.process_query("Compare the boys and girls pass percentage")
    assert out_cmp["path"] == "path_a_direct"
    assert mem_multi.last_analysis is not None
    assert mem_multi.last_analysis["query_type"] == "gender_comparison"
    assert mem_multi.last_analysis["dataset_version"] == disp_multi.dataset_version

    captured_followup_calls = []

    async def fake_post_followup(url, json=None, headers=None, **kwargs):
        captured_followup_calls.append({"url": url, "json": json})
        return make_mock_response({
            "message": {
                "role": "assistant",
                "content": (
                    "**Female students** performed better overall with a **66.67%** pass rate (2/3) "
                    "and **189.33** average marks, compared to **50.0%** (2/4) and **174.25** for male students. "
                    "Both cohorts are small (4 male and 3 female appeared), so the difference should be interpreted with caution."
                ),
                "thinking": "Leaked reasoning text that must not appear.",
            },
            "prompt_eval_count": 160,
            "eval_count": 64,
        })

    with patch("httpx.AsyncClient.post", side_effect=fake_post_followup):
        out_interp = await disp_multi.process_query("So tell who performed well in the exam?")

    assert out_interp["path"] == "path_b_llm"
    assert out_interp["intent"] != "general_synthesis"
    assert len(captured_followup_calls) == 1
    sys_msg = captured_followup_calls[0]["json"]["messages"][0]["content"]
    assert "Male Pass Rate: 50.0%" in sys_msg
    assert "Female Pass Rate: 66.67%" in sys_msg
    assert "174.25" in sys_msg and "189.33" in sys_msg
    assert "Sample size context: Male appeared (4) vs Female appeared (3)" in sys_msg
    assert "Leaked reasoning text" not in out_interp["answer"]
    assert "Female students" in out_interp["answer"]
    # Underlying structured analysis must remain anchored to gender_comparison
    assert mem_multi.last_analysis["query_type"] == "gender_comparison"
    print("Gender comparison -> evaluative follow-up: PASS")

    # 6.2 Student entity slot persistence -> pronoun follow-ups
    mem_student = ConversationMemory()
    disp_student = HybridIntelligenceDispatcher(dataset, memory=mem_student)
    out_stu1 = await disp_student.process_query("Tell me about BALAJI M")
    assert out_stu1["path"] == "path_a_direct"
    assert mem_student.last_student_name == "BALAJI M"
    assert mem_student.last_student_reg == "24UCS250904"

    out_stu2 = await disp_student.process_query("What are his failed subjects?")
    assert out_stu2["path"] == "path_a_direct"
    assert out_stu2["intent"] == "student_lookup"
    assert "BALAJI M" in out_stu2["answer"]
    assert "24UCS250904" in out_stu2["answer"]

    out_stu3 = await disp_student.process_query("How did he perform?")
    assert out_stu3["path"] == "path_a_direct"
    assert out_stu3["intent"] == "student_lookup"
    assert "BALAJI M" in out_stu3["answer"]
    print("Student entity slot persistence & pronoun follow-up: PASS")

    # 6.3 Dataset version invalidation
    mem_swap = ConversationMemory()
    disp_a = HybridIntelligenceDispatcher(dataset, memory=mem_swap)
    hash_a = disp_a.dataset_version
    await disp_a.process_query("Compare the boys and girls pass percentage")
    assert len(mem_swap.history) == 2
    assert mem_swap.last_analysis is not None

    dataset_b = copy.deepcopy(dataset)
    # Modify a female student's result so Dataset B has a distinct version hash and metrics
    dataset_b[3]["subjects"][1]["total"] = "55"
    dataset_b[3]["subjects"][1]["result"] = "PASS"

    disp_b = HybridIntelligenceDispatcher(dataset_b, memory=mem_swap)
    hash_b = disp_b.dataset_version
    assert hash_b == compute_dataset_version(dataset_b)
    assert hash_b != hash_a
    assert len(mem_swap.history) == 0
    assert mem_swap.last_analysis is None
    assert mem_swap.dataset_version == hash_b

    captured_post_swap = []

    async def fake_post_after_swap(url, json=None, headers=None, **kwargs):
        captured_post_swap.append({"url": url, "json": json})
        return make_mock_response({
            "message": {
                "role": "assistant",
                "content": "Overall class pass rate is **71.43%** (5 out of 7 appeared students passed).",
            },
            "prompt_eval_count": 110,
            "eval_count": 25,
        })

    with patch("httpx.AsyncClient.post", side_effect=fake_post_after_swap):
        out_after_swap = await disp_b.process_query("So tell who performed well in the exam?")

    assert out_after_swap["path"] == "path_b_llm"
    assert out_after_swap["intent"] == "general_synthesis"
    post_swap_sys = captured_post_swap[0]["json"]["messages"][0]["content"]
    assert "Male Pass Rate: 50.0%" not in post_swap_sys
    assert "71.43%" in post_swap_sys
    print("Dataset version invalidation & stale context isolation: PASS\n")

    print("=== 7. Testing Upgraded Operations, Safety Guards, Caching & Concurrency ===")
    from intelligence import ContextBuilder, global_data_store_registry
    import tempfile
    import json

    # 7.1 Word-boundary subject resolution ('required' must NOT match 'ui')
    schema_wb = AcademicSchema([
        {
            "name": "TEST STU",
            "register_no": "24UCS250999",
            "gender": "Male",
            "community": "BC",
            "subjects": [
                {"semester": "IV", "code": "23UCSS5", "title": "Naan - Mudhalvan : UI / UX Design", "total": "95", "result": "PASS"},
                {"semester": "IV", "code": "23UCS07", "title": "Java Programming", "total": "80", "result": "PASS"},
            ],
        }
    ])
    assert schema_wb.resolve_subject("students who failed in required subjects") is None
    assert schema_wb.resolve_subject("who topped in UI/UX Design") == "23UCSS5"

    # 7.2 Separated totals check (BALAJI M: core 255, arrear 60, overall 315)
    balaji = engine.store.reg_index["24ucs250904"]
    assert balaji["current_semester_total"] == 255
    assert balaji["arrear_total"] == 60
    assert balaji["overall_total"] == 315
    assert balaji["total"] == 255

    # 7.3 Absentee distinction with parser-style total='-' and result='ABSENT'
    parser_absent_ds = copy.deepcopy(dataset)
    parser_absent_ds.append({
        "name": "PARSER ABSENT",
        "register_no": "24UCS250990",
        "gender": "Female",
        "community": "BC",
        "subjects": [
            {"semester": "IV", "code": "23UCS07", "title": "Java Programming", "total": "-", "result": "ABSENT"},
            {"semester": "IV", "code": "23ASTM2", "title": "Mathematical Statistics - II", "total": "50", "result": "PASS"},
            {"semester": "IV", "code": "23FEL04", "title": "Foundation English - IV", "total": "55", "result": "PASS"},
        ],
    })
    d_abs = HybridIntelligenceDispatcher(parser_absent_ds)
    out_abs = await d_abs.process_query("How many students were absent?")
    assert out_abs["path"] == "path_a_direct"
    assert out_abs["intent"] == "absentee_analysis"
    assert "PARSER ABSENT" in out_abs["answer"]
    assert "VIKRAM T" in out_abs["answer"]

    # 7.4 Community comparison, highest failure rate subject, most arrears, invalid reg, clarification
    d_full = HybridIntelligenceDispatcher(dataset)
    out_comm = await d_full.process_query("Compare pass percentages across communities")
    assert out_comm["intent"] == "community_comparison"
    assert "BC" in out_comm["answer"] and "MBC" in out_comm["answer"]

    out_srank = await d_full.process_query("Which subject has the highest failure rate?")
    assert out_srank["intent"] == "subject_ranking"
    assert "23ASTM2" in out_srank["answer"]

    out_arr_rank = await d_full.process_query("Which students have the most arrears?")
    assert out_arr_rank["intent"] == "arrear_ranking"
    assert "DINESH V" in out_arr_rank["answer"]

    out_bad_reg = await d_full.process_query("Find the result of registration number 99XYZ0001")
    assert out_bad_reg["intent"] == "student_lookup"
    assert "No student record found" in out_bad_reg["answer"]

    out_vague = await d_full.process_query("results")
    assert out_vague["path"] == "path_a_clarification"

    # 7.5 Cross-semester comparison (existing vs missing semester)
    out_sem_avail = await d_full.process_query("Compare semester 2 and semester 4")
    assert out_sem_avail["intent"] == "semester_comparison"
    assert "Semester IV" in out_sem_avail["answer"] and "Semester II" in out_sem_avail["answer"]

    out_sem_missing = await d_full.process_query("Compare semester 4 and semester 5")
    assert out_sem_missing["intent"] == "semester_comparison"
    assert "Unavailable" in out_sem_missing["answer"] and "V" in out_sem_missing["answer"]

    # 7.6 Cohort follow-up refinement ("Show students who failed" -> "Which of them belong to the SC community?")
    mem_cohort = ConversationMemory()
    d_cohort = HybridIntelligenceDispatcher(dataset, memory=mem_cohort)
    out_c1 = await d_cohort.process_query("Show failed students")
    assert "SNEHA K" in out_c1["answer"] and "DINESH V" in out_c1["answer"]
    out_c2 = await d_cohort.process_query("Which of them belong to the SC community?")
    assert out_c2["path"] == "path_a_direct"
    assert "SNEHA K" in out_c2["answer"]
    assert "DINESH V" not in out_c2["answer"]

    # 7.7 Empty dataset & missing fields safety
    d_empty = HybridIntelligenceDispatcher([])
    out_empty_ds = await d_empty.process_query("Who is the class topper?")
    assert out_empty_ds["intent"] == "empty"
    assert out_empty_ds["tokens_consumed"] == 0

    d_missing = HybridIntelligenceDispatcher([{"name": "PARTIAL STU", "register_no": "24UCS01", "subjects": []}])
    out_miss = await d_missing.process_query("What is the pass percentage?")
    assert out_miss["path"] == "path_a_direct"

    # 7.8 Context-size caps & ConnectError / Malformed LLM JSON plan handling
    cb = ContextBuilder(max_facts=2, max_chars=180)
    res_many = d_full.engine.execute(QueryPlan(operation="ranking", limit=10))
    ctx_str = cb.build_verified_context(res_many, d_full.schema)
    assert "truncated by context budget" in ctx_str

    async def fake_post_malformed_json(url, json=None, headers=None, **kwargs):
        return make_mock_response({"message": {"content": "NOT VALID JSON {{"}, "prompt_eval_count": 50, "eval_count": 10})

    with patch("httpx.AsyncClient.post", side_effect=fake_post_malformed_json):
        out_complex_fb = await d_full.process_query("Show BC students who scored above 80 in Java")
    assert out_complex_fb["path"] == "path_b_llm"

    async def fake_post_valid_json_plan(url, json=None, headers=None, **kwargs):
        return make_mock_response({
            "message": {
                "content": '{"operation": "conditional", "target": "student", "filters": [{"field": "community", "op": "==", "val": "BC"}, {"field": "marks.23UCS07", "op": ">=", "val": 90}], "limit": 10}'
            },
            "prompt_eval_count": 90,
            "eval_count": 30,
        })

    with patch("httpx.AsyncClient.post", side_effect=fake_post_valid_json_plan):
        out_llm_plan = await d_full.process_query("Show BC students who scored above 90 in Java")
    assert out_llm_plan["path"] == "path_a_direct"
    assert out_llm_plan["intent"] == "llm_structured_plan"
    assert "BALAJI M" in out_llm_plan["answer"] and "KAVIN R" in out_llm_plan["answer"]

    async def fake_post_connect_err(url, json=None, headers=None, **kwargs):
        raise httpx.ConnectError("Connection refused")

    with patch("httpx.AsyncClient.post", side_effect=fake_post_connect_err):
        out_conn_err = await d_full.process_query("Recommend steps to improve pass rate")
    assert out_conn_err["path"] == "path_b_llm"
    assert "Verified Class Performance Overview" in out_conn_err["answer"]

    # 7.9 Cache hit & JSON file reload invalidation
    out_cache1 = await d_full.process_query("Who is the class topper?")
    out_cache2 = await d_full.process_query("Who is the class topper?")
    assert out_cache2["cache_hit"] is True

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False, encoding="utf-8") as tf:
        json.dump(dataset, tf)
        temp_json_path = tf.name
    try:
        s1 = global_data_store_registry.load_json_cached(temp_json_path)
        s2 = global_data_store_registry.load_json_cached(temp_json_path)
        assert s1 is s2
    finally:
        os.unlink(temp_json_path)

    # 7.10 Concurrent requests safety
    concurrent_queries = [
        "Who is the class topper?",
        "What is the pass percentage?",
        "How many students were absent?",
        "Compare pass percentages across communities",
        "Tell me about BALAJI M",
        "Which subject has the highest failure rate?",
        "Which students have the most arrears?",
        "Compare boys and girls performance",
    ]
    concurrent_results = await asyncio.gather(
        *(d_full.process_query(q) for q in concurrent_queries)
    )
    assert len(concurrent_results) == len(concurrent_queries)
    assert all(r["answer"] for r in concurrent_results)

    # 7.11 FastAPI /ask-ai contract test
    from fastapi.testclient import TestClient
    import main as app_main

    client = TestClient(app_main.app)
    app_main.reset_state()
    r_empty = client.post("/ask-ai", json={"question": "Who is the topper?"})
    assert r_empty.status_code == 400

    with app_main.state_lock:
        app_main.state["results"] = dataset
    r_ok = client.post("/ask-ai", json={"question": "Who is the class topper?"})
    assert r_ok.status_code == 200
    body = r_ok.json()
    assert set(["answer", "path", "intent", "tokens_consumed", "input_tokens", "output_tokens", "metrics"]).issubset(body.keys())
    assert "BALAJI M" in body["answer"]
    app_main.reset_state()
    print("Upgraded operations, safety guards, caching & concurrency: PASS\n")

    print("=== 8. Regression Tests: Ranking, Community, Backlog, Validation & Verification ===")
    d_reg = HybridIntelligenceDispatcher(dataset)

    # 8.1 Parameter extraction verification
    p_girl3, _, _ = d_reg.planner.plan_query("Who is the third highest-scoring girl?", d_reg.schema)
    assert p_girl3.meta["extracted_params"]["intent"] == "student_ranking"
    assert p_girl3.meta["extracted_params"]["filters"] == {"gender": "Female"}
    assert p_girl3.meta["extracted_params"]["rank"] == 3
    assert p_girl3.meta["extracted_params"]["sort"] == "descending"
    assert p_girl3.meta["extracted_params"]["metric"] == "total_marks"

    p_top2, _, _ = d_reg.planner.plan_query("Who is the second class topper?", d_reg.schema)
    assert p_top2.meta["extracted_params"]["intent"] == "student_ranking"
    assert p_top2.meta["extracted_params"]["filters"] == {}
    assert p_top2.meta["extracted_params"]["rank"] == 2

    # 8.2 Class Rank 1, 2, 3 (dense tie-aware vs competition policy)
    r_c1 = await d_reg.process_query("Who is the class topper?")
    assert "BALAJI M" in r_c1["answer"] and "PRIYA S" in r_c1["answer"] and "KAVIN R" in r_c1["answer"]

    r_c2 = await d_reg.process_query("Who is the second highest of the class?")
    assert r_c2["path"] == "path_a_direct"
    assert "ANITHA M" in r_c2["answer"] and "190" in r_c2["answer"]
    assert "BALAJI M" not in r_c2["answer"]

    r_c2_b = await d_reg.process_query("Who is the second class topper?")
    assert "ANITHA M" in r_c2_b["answer"]

    r_c3 = await d_reg.process_query("Who is third highest of the class?")
    assert "SNEHA K" in r_c3["answer"] and "123" in r_c3["answer"]

    # Explicit competition policy when Rank 1 is a 3-way tie -> Rank 2 skipped, clearly explained
    r_comp2 = d_reg.engine.execute(QueryPlan(operation="ranking", target_rank=2, ranking_policy="competition"))
    assert r_comp2.data == []
    assert "Competition Rank 2" in r_comp2.summary_markdown and "ANITHA M" in r_comp2.summary_markdown

    # 8.3 Female Rank 1, 2, 3 & Male Rank 2 & Community-filtered ranking
    r_f1 = await d_reg.process_query("Who is the female topper?")
    assert "PRIYA S" in r_f1["answer"]
    r_f2 = await d_reg.process_query("Second highest mark scored girl?")
    assert "ANITHA M" in r_f2["answer"] and "PRIYA S" not in r_f2["answer"]
    r_f3 = await d_reg.process_query("Third highest mark scored girl?")
    assert "SNEHA K" in r_f3["answer"] and "123" in r_f3["answer"]

    r_m2 = await d_reg.process_query("Who is the second highest boy?")
    assert "PRAVEEN S" in r_m2["answer"] and "100" in r_m2["answer"]

    r_mbc2 = await d_reg.process_query("Who is the second highest in MBC community?")
    assert "DINESH V" in r_mbc2["answer"] and "87" in r_mbc2["answer"]

    # 8.4 Unavailable rank must NOT fall back to Rank 1
    r_f4 = await d_reg.process_query("Fourth highest mark scored girl?")
    assert "not available" in r_f4["answer"].lower()
    assert "PRIYA S" not in r_f4["answer"]

    # 8.5 Lowest individual score vs Lowest community average vs Minimum per community vs Ambiguity
    r_low_stu = await d_reg.process_query("Who is the lowest-scoring student?")
    assert r_low_stu["path"] == "path_a_direct"
    assert "DINESH V" in r_low_stu["answer"] and "87" in r_low_stu["answer"]
    assert "VIKRAM T" not in r_low_stu["answer"]  # Fully absent student must NOT be lowest scorer

    # Ensure prior failed-student query does NOT contaminate community analysis
    await d_reg.process_query("Who failed in more than 2 subjects?")
    r_low_comm = await d_reg.process_query("Which community has the lowest average marks?")
    assert r_low_comm["intent"] == "community_analysis"
    assert "SC" in r_low_comm["answer"] and "BC" in r_low_comm["answer"] and "MBC" in r_low_comm["answer"]
    res_comm_exec = d_reg.engine.execute(QueryPlan(operation="community_analysis", order_dir="asc"))
    assert res_comm_exec.data["lowest_by_average"]["community"] == "SC"
    assert res_comm_exec.data["lowest_by_average"]["average_marks"] == 111.5

    r_comm_min = await d_reg.process_query("Show the lowest-scoring student in each community")
    assert r_comm_min["intent"] == "community_analysis"
    assert "ANITHA M" in r_comm_min["answer"] and "190" in r_comm_min["answer"]
    assert "DINESH V" in r_comm_min["answer"] and "87" in r_comm_min["answer"]
    assert "PRAVEEN S" in r_comm_min["answer"] and "100" in r_comm_min["answer"]

    r_comm_fail = await d_reg.process_query("Community-wise failure analysis")
    assert r_comm_fail["intent"] == "community_analysis"
    assert "Total Failed Subj" in r_comm_fail["answer"]

    # Ambiguous questions must trigger clarification rather than guessing
    r_ambig_comm = await d_reg.process_query("Which community guys had lowest mark?")
    assert r_ambig_comm["path"] == "path_a_clarification"
    assert "clarify" in r_ambig_comm["answer"].lower()

    d_cold = HybridIntelligenceDispatcher(dataset)
    r_ambig_rank = await d_cold.process_query("Who is the second highest?")
    assert r_ambig_rank["path"] == "path_a_clarification"

    # Missing / unknown community handled transparently
    ds_unknown_comm = copy.deepcopy(dataset)
    ds_unknown_comm.append({
        "name": "NO COMM STU",
        "register_no": "24UCS250998",
        "gender": "Male",
        "subjects": [{"semester": "IV", "code": "23UCS07", "title": "Java Programming", "total": "60", "result": "PASS"}],
    })
    d_unk = HybridIntelligenceDispatcher(ds_unknown_comm)
    r_unk_comm = await d_unk.process_query("Compare pass percentages across communities")
    assert "UNKNOWN" in r_unk_comm["answer"]

    # Semester-filtered ranking & Top 10
    r_sem2_top = await d_reg.process_query("Who is the topper in semester 2?")
    assert "BALAJI M" in r_sem2_top["answer"] and "60" in r_sem2_top["answer"]
    r_top10 = await d_reg.process_query("Who are the top 10 performers?")
    assert "BALAJI M" in r_top10["answer"] and "DINESH V" in r_top10["answer"]

    # 8.6 Minimum positive backlog count with ties (and higher backlogs excluded; zero-backlog & absent handled explicitly)
    r_min_bl = await d_reg.process_query("Who has the lowest count of backlogs?")
    assert r_min_bl["intent"] == "arrear_ranking"
    assert "Minimum Positive Backlog Count**: **1**" in r_min_bl["answer"]
    assert "BALAJI M" in r_min_bl["answer"] and "SNEHA K" in r_min_bl["answer"]
    assert "DINESH V" not in r_min_bl["answer"]  # 3 backlogs excluded
    assert "Zero-Backlog (Cleared) Students Excluded**: 3" in r_min_bl["answer"]
    assert "Absent / Incomplete Students Excluded**: 2" in r_min_bl["answer"]

    r_zero_bl = await d_reg.process_query("Who has 0 backlogs?")
    assert "Minimum Backlog Count (Including Zero)**: **0**" in r_zero_bl["answer"]
    for clear_stu in ["PRIYA S", "KAVIN R", "ANITHA M"]:
        assert clear_stu in r_zero_bl["answer"]
    assert "VIKRAM T" not in r_zero_bl["answer"]  # Absent student not marked as 0-backlog cleared

    # 8.7 Academic stats denominator & incomplete result handling (no silent reclassification)
    ds_incomplete = copy.deepcopy(dataset)
    ds_incomplete.append({
        "name": "WITHHELD STU",
        "register_no": "24UCS250995",
        "gender": "Female",
        "community": "BC",
        "subjects": [
            {"semester": "IV", "code": "23UCS07", "title": "Java Programming", "total": "75", "result": "PASS"},
            {"semester": "IV", "code": "23ASTM2", "title": "Mathematical Statistics - II", "total": "-", "result": "WH"},
            {"semester": "IV", "code": "23FEL04", "title": "Foundation English - IV", "total": "65", "result": "PASS"},
        ],
    })
    d_inc = HybridIntelligenceDispatcher(ds_incomplete)
    agg_inc = d_inc.engine.execute(QueryPlan(operation="aggregation"))
    agg_d = agg_inc.data
    assert agg_d["total_students"] == 9
    assert agg_d["incomplete_result_students"] == 1
    assert agg_d["passed_students"] == 4  # WITHHELD STU must NOT be counted as passed
    assert (
        agg_d["passed_students"]
        + agg_d["failed_students"]
        + agg_d["partially_absent_only_students"]
        + agg_d["fully_absent_students"]
        + agg_d["incomplete_result_students"]
    ) == agg_d["total_students"]
    assert agg_d["denominator"] == "appeared_students"

    # 8.8 Multi-turn Section 6 ranking sequence + pronoun lookup ("What is her community?")
    mem_rank = ConversationMemory()
    d_mrank = HybridIntelligenceDispatcher(dataset, memory=mem_rank)
    s1 = await d_mrank.process_query("Who is the class topper?")
    assert "BALAJI M" in s1["answer"]
    s2 = await d_mrank.process_query("Who is second?")
    assert "ANITHA M" in s2["answer"]
    s3 = await d_mrank.process_query("Who is third?")
    assert "SNEHA K" in s3["answer"] and "123" in s3["answer"]
    s4 = await d_mrank.process_query("Who is the second-highest female student?")
    assert "ANITHA M" in s4["answer"] and "190" in s4["answer"]
    s5 = await d_mrank.process_query("What is her community?")
    assert s5["intent"] == "student_lookup"
    assert "ANITHA M" in s5["answer"] and "BC" in s5["answer"]
    # Explicit fresh class topper query clears stale Female context
    s6 = await d_mrank.process_query("Who is the class topper?")
    assert "BALAJI M" in s6["answer"] and "PRIYA S" in s6["answer"] and "KAVIN R" in s6["answer"]

    # 8.9 Hallucination prevention: validator rejects & retries once, then falls back cleanly
    hallucinated_payloads = [
        "Student RAHUL KUMAR (99FAKE999) scored 999 marks.",
        "**RAHUL KUMAR** achieved Rank 9 with 88.8% pass rate.",
        "SC community scored 92.5% overall.",
        "Overall pass rate is 99.9% today.",
    ]
    for bad_text in hallucinated_payloads:
        async def fake_post_bad(url, json=None, headers=None, **kwargs):
            return make_mock_response({
                "message": {"content": bad_text},
                "prompt_eval_count": 100,
                "eval_count": 20,
            })

        with patch("httpx.AsyncClient.post", side_effect=fake_post_bad):
            out_verif = await d_reg.process_query("Recommend steps to improve pass percentage")
        assert out_verif["validation_retried"] is True
        assert out_verif["validation_fallback"] is True
        assert "99FAKE999" not in out_verif["answer"]
        assert "RAHUL KUMAR" not in out_verif["answer"]
        assert "Verified Class Performance Overview" in out_verif["answer"]

    # 8.10 Real project HTML fixture test (backend/test_result.html via parser.py)
    test_html_path = os.path.join(BACKEND_DIR, "test_result.html")
    if os.path.exists(test_html_path):
        from parser import parse_result_html
        with open(test_html_path, "r", encoding="utf-8") as hf:
            parsed_real = parse_result_html(hf.read())
        assert parsed_real is not None and parsed_real["register_no"] == "24UCS250904"
        parsed_real["gender"] = "Male"
        parsed_real["community"] = "BC"
        d_real = HybridIntelligenceDispatcher([parsed_real])
        out_real = await d_real.process_query("Tell me about 24UCS250904")
        assert "BALAJI M" in out_real["answer"] and "23UCS07" in out_real["answer"]

    print("All regression tests (Ranking, Community, Backlog, Stats, Follow-ups, Verification): PASS\n")

    # ── Section 9: 4-Column Upload Validation & 7-Section HTML Report ──
    print("9. Testing 4-Column Upload Validation & 7-Section HTML Report...")
    from fastapi.testclient import TestClient
    import main as app_main
    from intelligence.data_store import AcademicDataStore
    from report_generator import generate_report_html

    orig_state = dict(app_main.state)
    try:
        client = TestClient(app_main.app)

        # Missing community column -> HTTP 400
        bad_csv = b"reg_no,dob,gender\n24UCS001,01-01-2006,Male\n"
        r_bad = client.post(
            "/upload",
            files={"file": ("students.csv", bad_csv, "text/csv")},
        )
        assert r_bad.status_code == 400, f"Expected 400, got {r_bad.status_code}: {r_bad.text}"
        assert "community" in r_bad.json().get("detail", "").lower(), r_bad.text

        # Empty reg_no value -> HTTP 400
        empty_reg_csv = b"reg_no,dob,gender,community\n,01-01-2006,Male,BC\n"
        r_empty_reg = client.post(
            "/upload",
            files={"file": ("students.csv", empty_reg_csv, "text/csv")},
        )
        assert r_empty_reg.status_code == 400, f"Expected 400 for empty reg_no, got {r_empty_reg.status_code}"

        # Valid 4-column CSV -> HTTP 200
        good_csv = (
            b"reg_no,dob,gender,community\n"
            b"24UCS001,01-01-2006,Male,BC\n"
            b"24UCS002,02-02-2006,Female,MBC\n"
        )
        r_good = client.post(
            "/upload",
            files={"file": ("students.csv", good_csv, "text/csv")},
        )
        assert r_good.status_code == 200, f"Expected 200, got {r_good.status_code}: {r_good.text}"
        up_body = r_good.json()
        assert up_body["total"] == 2
        assert up_body["students"][0]["community"] == "BC"
        assert up_body["students"][1]["gender"] == "Female"
    finally:
        with app_main.state_lock:
            app_main.state.clear()
            app_main.state.update(orig_state)

    # Empty dataset report
    assert generate_report_html([]) == "<h1>No data available</h1>"

    # Full dataset 7-section report
    report_html = generate_report_html(dataset)
    for sec_idx in range(1, 8):
        sec_marker = f'id="sec-0{sec_idx}"'
        count = report_html.count(sec_marker)
        assert count == 1, f"Expected {sec_marker} exactly once, found {count}"

    report_json_line = next(
        (ln.strip() for ln in report_html.splitlines() if ln.strip().startswith("const REPORT = ")),
        None,
    )
    assert report_json_line is not None, "Missing embedded const REPORT JSON in report.html"
    report_payload = json.loads(report_json_line[len("const REPORT = "):].rstrip(";"))

    for required_key in ("overview", "subjects", "students", "attention", "arrears", "demographics", "insights"):
        assert required_key in report_payload, f"Missing report key: {required_key}"

    rep_store = AcademicDataStore(dataset)
    rep_engine = AcademicQueryEngine(dataset, store=rep_store)
    rep_agg = rep_engine.execute(QueryPlan(operation="aggregation")).data
    ov = report_payload["overview"]
    assert ov["total_enrolled"] == rep_agg["total_students"]
    assert ov["appeared"] == rep_agg["appeared_students"]
    assert ov["passed_all"] == rep_agg["passed_students"]
    assert ov["failed"] == rep_agg["failed_students"]
    assert ov["fully_absent"] == rep_agg["fully_absent_students"]
    assert ov["pass_percentage"] == rep_agg["pass_percentage"]

    demo = report_payload["demographics"]
    assert demo["male_stats"]["enrolled"] == 5
    assert demo["female_stats"]["enrolled"] == 3
    assert len(demo.get("communities", [])) >= 2, f"Expected community breakdown in demographics: {demo}"
    assert demo.get("gender_disclosure") and demo.get("community_disclosure")

    # Non-arrear subset report should still render all 7 sections cleanly
    no_arrear_subset = [
        s for s in dataset
        if not any(sub.get("is_arrear") for sub in s.get("subjects", []))
    ][:2]
    assert len(no_arrear_subset) >= 1
    clean_html = generate_report_html(no_arrear_subset)
    for sec_idx in range(1, 8):
        assert clean_html.count(f'id="sec-0{sec_idx}"') == 1

    print("9. 4-Column Upload & 7-Section HTML Report Tests: PASS\n")
    print("ALL TESTS COMPLETED SUCCESSFULLY!")


if __name__ == "__main__":
    asyncio.run(run_tests())
