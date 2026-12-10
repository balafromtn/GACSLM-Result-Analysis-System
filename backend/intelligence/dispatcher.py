"""
dispatcher.py — Dual-Path Hybrid Intelligence Dispatcher.

Coordinates:
  - Cached AcademicDataStore (zero repeated JSON/DataFrame rebuilds per query)
  - Path A: Direct Analytical Responses (Instant, 0 LLM Tokens, deterministic Python)
  - Optional Safe JSON QueryPlan Extraction (for complex multi-condition questions)
  - ContextBuilder (budgeted verified facts, scope & methodology — never sends full dataset)
  - Path B: LLM-Assisted Responses via Ollama /api/chat (no thinking leakage, real token metrics)
"""

from dataclasses import replace
import logging
import re
import time
from typing import Any
import httpx

from .context_builder import ContextBuilder, verify_llm_response
from .data_store import AcademicDataStore, global_data_store_registry
from .engine import AcademicQueryEngine, QueryPlan, QueryResult
from .memory import ConversationMemory
from .planner import QueryPlanner

logger = logging.getLogger(__name__)


def sanitize_llm_response(text: str) -> str:
    """Strip explicit inline <think>...</think> tags and unescape table pipes."""
    if not text:
        return ""

    cleaned = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL | re.IGNORECASE)
    # Unescape backslash-escaped Markdown pipes emitted by LLMs (e.g. "\| Metric | ...")
    cleaned = re.sub(r"\\\|", "|", cleaned)
    return cleaned.strip()


class HybridIntelligenceDispatcher:
    """Orchestrates query planning, cached Python execution, context budgeting, and Ollama dispatch."""

    def __init__(
        self,
        raw_results: list[dict],
        llm_api_base: str = "http://localhost:11434/v1",
        llm_model: str = "qwen3.5:4b",
        llm_api_key: str = "ollama",
        llm_timeout: float = 180.0,
        memory: ConversationMemory | None = None,
        store: AcademicDataStore | None = None,
        max_context_facts: int = 18,
        max_context_chars: int = 2400,
    ):
        self.raw_results = raw_results or []
        self.llm_api_base = llm_api_base
        self.llm_model = llm_model
        self.llm_api_key = llm_api_key
        self.llm_timeout = llm_timeout

        self.store = store or global_data_store_registry.get_or_create(self.raw_results)
        self.schema = self.store.schema
        self.engine = AcademicQueryEngine(self.raw_results, store=self.store)
        self.planner = QueryPlanner()
        self.context_builder = ContextBuilder(
            max_facts=max_context_facts,
            max_chars=max_context_chars,
        )
        self.memory = memory if memory is not None else ConversationMemory()
        self.dataset_version = self.store.dataset_version
        self.memory.sync_dataset_version(self.dataset_version)

    def _build_chat_endpoint(self) -> str:
        """Normalize LLM_API_BASE (e.g. .../v1 or .../api/chat) to Ollama's native /api/chat endpoint."""
        api_base = self.llm_api_base.strip().rstrip("/")
        for suffix in ("/v1/chat/completions", "/api/chat", "/v1"):
            if api_base.endswith(suffix):
                api_base = api_base[: -len(suffix)].rstrip("/")
                break
        return f"{api_base}/api/chat"

    def _record_memory_turn(
        self,
        user_question: str,
        final_answer: str,
        plan: QueryPlan,
        query_result: QueryResult,
        intent: str,
    ) -> None:
        """Populate entity slots and save structured analytical memory when appropriate."""
        gender = next(
            (str(f.val) for f in plan.filters if f.field == "gender"),
            None,
        )
        community = next(
            (str(f.val) for f in plan.filters if f.field == "community"),
            None,
        )
        subject_code = plan.subject_code

        student_name = None
        student_reg = None
        if query_result.success:
            data = query_result.data
            if isinstance(data, dict) and "register_no" in data and "name" in data:
                student_name = data.get("name")
                student_reg = data.get("register_no")
            elif isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict):
                if "register_no" in data[0] and "name" in data[0]:
                    student_name = data[0].get("name")
                    student_reg = data[0].get("register_no")

        is_follow_up_interp = bool((plan.meta or {}).get("follow_up_interpretation"))
        recorded_query_type = (
            (plan.meta or {}).get("inherited_intent") or intent
            if is_follow_up_interp
            else intent
        )

        # Clear stale demographic memory whenever a fresh non-filtered query runs
        clear_demographics = (
            not is_follow_up_interp
            and gender is None
            and community is None
            and intent in ("topper", "ranking", "student_ranking", "pass_percentage", "community_analysis", "community_comparison")
        )

        analysis_snapshot = None
        if (
            not is_follow_up_interp
            and query_result.success
            and intent not in ("general_synthesis", "clarification", "empty")
        ):
            plan_copy = replace(
                plan,
                filters=list(plan.filters),
                group_by=list(plan.group_by),
                aggregations=list(plan.aggregations),
                compare_groups=list(plan.compare_groups),
                meta=dict(plan.meta or {}),
            )
            analysis_snapshot = {
                "dataset_version": self.dataset_version,
                "query_type": intent,
                "intent": intent,
                "plan": plan_copy,
                "filters": {f.field: f.val for f in plan.filters},
                "verified_facts": list(query_result.verified_facts),
                "summary_markdown": query_result.summary_markdown,
                "data": query_result.data,
            }

        self.memory.record_turn(
            user_query=user_question,
            assistant_response=final_answer,
            query_type=recorded_query_type,
            subject_code=subject_code,
            student_name=student_name,
            student_reg=student_reg,
            gender=gender,
            community=community,
            rank=plan.target_rank,
            order_dir=plan.order_dir if plan.operation == "ranking" else None,
            clear_demographics=clear_demographics,
            analysis=analysis_snapshot,
        )

    async def _call_ollama_chat(
        self,
        messages: list[dict[str, str]],
        num_predict: int = 350,
        temperature: float = 0.1,
        json_format: bool = False,
    ) -> tuple[str, int, int]:
        """Send a single non-streaming /api/chat request to Ollama and return (content, in_tok, out_tok)."""
        endpoint = self._build_chat_endpoint()
        headers = {"Content-Type": "application/json"}
        if self.llm_api_key:
            headers["Authorization"] = f"Bearer {self.llm_api_key}"

        payload: dict[str, Any] = {
            "model": self.llm_model,
            "messages": messages,
            "stream": False,
            "think": False,
            "keep_alive": "15m",
            "options": {
                "temperature": temperature,
                "num_predict": num_predict,
            },
        }
        if json_format:
            payload["format"] = "json"

        async with httpx.AsyncClient(timeout=self.llm_timeout) as client:
            response = await client.post(endpoint, json=payload, headers=headers)
            response.raise_for_status()
            data = response.json()

        input_tokens = int(data.get("prompt_eval_count") or 0)
        output_tokens = int(data.get("eval_count") or 0)
        msg = data.get("message") or {}
        raw_content = msg.get("content", "") if isinstance(msg, dict) else ""
        return raw_content, input_tokens, output_tokens

    async def _try_llm_query_plan(self, user_question: str) -> tuple[QueryPlan | None, int, int]:
        """Use Qwen structured JSON output to build a validated QueryPlan for complex queries."""
        prompt = self.planner.build_llm_planning_prompt(user_question, self.schema)
        messages = [
            {"role": "system", "content": "Output only a valid JSON QueryPlan matching the schema."},
            {"role": "user", "content": prompt},
        ]
        try:
            raw_json, in_tok, out_tok = await self._call_ollama_chat(
                messages=messages,
                num_predict=220,
                temperature=0.0,
                json_format=True,
            )
            parsed = self.planner.parse_llm_plan_json(raw_json, self.schema, user_question)
            if parsed is not None:
                valid, _ = self.engine.validate_plan(parsed)
                if valid:
                    return parsed, in_tok, out_tok
            return None, in_tok, out_tok
        except Exception as e:
            logger.debug(f"LLM structured planning skipped/failed ({e}); using fallback plan.")
            return None, 0, 0

    async def process_query(self, user_question: str) -> dict[str, Any]:
        """
        Executes query along the optimal path:
          - Path A (Direct): Instant Python evaluation for clear factual questions.
          - Optional Structured JSON Planning -> Validated Python Execution for complex filters.
          - Path B (LLM): Compact budgeted verified facts passed to Qwen via Ollama /api/chat.
        """
        t_start = time.perf_counter()
        self.memory.sync_dataset_version(self.dataset_version)

        if not self.store.students:
            t_total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            return {
                "answer": "No student examination records are available. Please upload and scrape results first.",
                "path": "path_a_direct",
                "intent": "empty",
                "tokens_consumed": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": {
                    "planning": 0.0,
                    "execution": 0.0,
                    "context_build": 0.0,
                    "inference": 0.0,
                    "total": t_total_ms,
                },
                "verified_facts_count": 0,
            }

        # Step 1: Deterministic Query Planning
        t_plan_start = time.perf_counter()
        plan, is_direct_path, intent = self.planner.plan_query(
            user_question, self.schema, self.memory
        )

        # Clarification handling for vague/ambiguous queries (no guessing)
        if intent == "clarification":
            t_plan_ms = round((time.perf_counter() - t_plan_start) * 1000, 2)
            clarification_msg = (plan.meta or {}).get("clarification_question") or (
                "Could you clarify what you would like to analyze? For example, you can ask:\n\n"
                "* Student lookup by register number or name (e.g., `24UCS250904`)\n"
                "* Class or subject toppers, or Top N ranking\n"
                "* Overall pass percentage, community/gender/semester comparison, or absentees\n"
                "* Students failing in a subject or with multiple arrears"
            )
            t_total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            return {
                "answer": clarification_msg,
                "path": "path_a_clarification",
                "intent": "clarification",
                "tokens_consumed": 0,
                "input_tokens": 0,
                "output_tokens": 0,
                "latency_ms": {
                    "planning": t_plan_ms,
                    "execution": 0.0,
                    "context_build": 0.0,
                    "inference": 0.0,
                    "total": t_total_ms,
                },
                "verified_facts_count": 0,
            }

        plan_in_tokens = 0
        plan_out_tokens = 0
        if intent == "needs_llm_plan":
            llm_plan, plan_in_tokens, plan_out_tokens = await self._try_llm_query_plan(user_question)
            if llm_plan is not None:
                plan = llm_plan
                intent = "llm_structured_plan"
                is_direct_path = True
            else:
                intent = "general_synthesis"
                is_direct_path = False

        t_plan_ms = round((time.perf_counter() - t_plan_start) * 1000, 2)

        # Step 2: Safe Python Execution
        query_result: QueryResult = self.engine.execute(plan)
        t_exec_ms = query_result.execution_time_ms

        # Step 3: Dispatch Decision
        if is_direct_path and query_result.success:
            final_answer = query_result.summary_markdown
            t_total_ms = round((time.perf_counter() - t_start) * 1000, 2)
            plan_tokens = plan_in_tokens + plan_out_tokens

            self._record_memory_turn(
                user_question=user_question,
                final_answer=final_answer,
                plan=plan,
                query_result=query_result,
                intent=intent,
            )

            logger.info(
                "Query processed [path=path_a_direct intent=%s cache_hit=%s] tokens(in=%d, out=%d, total=%d) "
                "latency_ms(plan=%.2f, exec=%.2f, infer=0.00, total=%.2f)",
                intent, query_result.cache_hit, plan_in_tokens, plan_out_tokens, plan_tokens,
                t_plan_ms, t_exec_ms, t_total_ms,
            )

            return {
                "answer": final_answer,
                "path": "path_a_direct",
                "intent": intent,
                "tokens_consumed": plan_tokens,
                "input_tokens": plan_in_tokens,
                "output_tokens": plan_out_tokens,
                "latency_ms": {
                    "planning": t_plan_ms,
                    "execution": t_exec_ms,
                    "context_build": 0.0,
                    "inference": 0.0,
                    "total": t_total_ms,
                },
                "verified_facts_count": len(query_result.verified_facts),
                "cache_hit": query_result.cache_hit,
            }

        # ── PATH B: LLM-Assisted Response (Budgeted Verified Facts Context) ──
        t_ctx_start = time.perf_counter()
        verified_context_str = self.context_builder.build_verified_context(
            query_result=query_result,
            schema=self.schema,
            filters_applied=query_result.applied_filters,
            methodology=query_result.methodology,
        )
        t_ctx_ms = round((time.perf_counter() - t_ctx_start) * 1000, 2)

        system_prompt = (
            "You are an academic intelligence assistant for student examination results.\n"
            "Answer the user's question directly in 2-5 concise sentences (or compact Markdown bullet points) "
            "using ONLY the VERIFIED FACTS provided below as the single source of truth.\n"
            "Preserve exact figures, names, register numbers, ranks, and ties from the verified facts "
            "without recalculating or altering any numbers.\n"
            "When comparing groups with noticeably different cohort sizes, explicitly mention the sample-size difference as context.\n"
            "Format key names, register numbers, ranks, and totals with **bold** Markdown.\n\n"
            f"{verified_context_str}"
        )

        messages = [{"role": "system", "content": system_prompt}]
        messages.extend(self.memory.get_compact_history())
        messages.append({"role": "user", "content": user_question})

        t_infer_start = time.perf_counter()
        input_tokens = plan_in_tokens
        output_tokens = plan_out_tokens
        validation_retried = False
        validation_fallback = False

        try:
            raw_answer, infer_in, infer_out = await self._call_ollama_chat(
                messages=messages,
                num_predict=350,
                temperature=0.1,
                json_format=False,
            )
            input_tokens += infer_in
            output_tokens += infer_out
            final_answer = sanitize_llm_response(raw_answer)
            if not final_answer:
                logger.info("LLM returned empty content; falling back to verified analytical summary.")
                final_answer = query_result.summary_markdown
                validation_fallback = True
            else:
                verified_ok, verify_reason = verify_llm_response(final_answer, query_result, self.store)
                if not verified_ok:
                    logger.warning(
                        "LLM response failed verification (%s); retrying once with strict prompt.",
                        verify_reason,
                    )
                    validation_retried = True
                    strict_messages = [
                        {
                            "role": "system",
                            "content": (
                                f"{system_prompt}\n\n"
                                f"STRICT VERIFICATION CORRECTION: Previous draft was rejected ({verify_reason}). "
                                "Output ONLY claims, names, register numbers, ranks, and exact figures present verbatim in VERIFIED FACTS."
                            ),
                        },
                        {"role": "user", "content": user_question},
                    ]
                    retry_raw, retry_in, retry_out = await self._call_ollama_chat(
                        messages=strict_messages,
                        num_predict=350,
                        temperature=0.0,
                        json_format=False,
                    )
                    input_tokens += retry_in
                    output_tokens += retry_out
                    retry_clean = sanitize_llm_response(retry_raw)
                    retry_ok, retry_reason = verify_llm_response(retry_clean, query_result, self.store)
                    if retry_ok:
                        final_answer = retry_clean
                    else:
                        logger.warning(
                            "LLM retry failed verification (%s); falling back to deterministic summary.",
                            retry_reason,
                        )
                        final_answer = query_result.summary_markdown
                        validation_fallback = True

        except Exception as e:
            logger.warning(f"LLM inference encountered error ({e}); falling back to verified analytical summary.")
            final_answer = query_result.summary_markdown
            validation_fallback = True

        t_infer_ms = round((time.perf_counter() - t_infer_start) * 1000, 2)
        t_total_ms = round((time.perf_counter() - t_start) * 1000, 2)
        tokens_consumed = input_tokens + output_tokens

        self._record_memory_turn(
            user_question=user_question,
            final_answer=final_answer,
            plan=plan,
            query_result=query_result,
            intent=intent,
        )

        logger.info(
            "Query processed [path=path_b_llm intent=%s model=%s cache_hit=%s retried=%s fallback=%s] tokens(in=%d, out=%d, total=%d) "
            "latency_ms(plan=%.2f, exec=%.2f, ctx=%.2f, infer=%.2f, total=%.2f)",
            intent, self.llm_model, query_result.cache_hit, validation_retried, validation_fallback,
            input_tokens, output_tokens, tokens_consumed,
            t_plan_ms, t_exec_ms, t_ctx_ms, t_infer_ms, t_total_ms,
        )

        return {
            "answer": final_answer,
            "path": "path_b_llm",
            "intent": intent,
            "tokens_consumed": tokens_consumed,
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "latency_ms": {
                "planning": t_plan_ms,
                "execution": t_exec_ms,
                "context_build": t_ctx_ms,
                "inference": t_infer_ms,
                "total": t_total_ms,
            },
            "verified_facts_count": len(query_result.verified_facts),
            "cache_hit": query_result.cache_hit,
            "validation_retried": validation_retried,
            "validation_fallback": validation_fallback,
        }
