"""
data_store.py — Thread-safe, versioned Academic Data Store and Query Result Cache.

Eliminates repeated dataset parsing, schema discovery, and DataFrame reconstruction
across /ask-ai requests while guaranteeing automatic invalidation whenever
scraped results or JSON files change.
"""

from collections import OrderedDict
import hashlib
import json
import os
import statistics
import threading
from typing import Any
import pandas as pd

from .schema import AcademicSchema, roman_to_int


def compute_dataset_version(results: list[dict] | None) -> str:
    """Compute a deterministic SHA-256 hex digest over canonicalized student records."""
    if not results:
        return hashlib.sha256(b"empty").hexdigest()

    canonical = []
    for r in results:
        reg = str(r.get("register_no") or r.get("reg_no") or "").strip()
        name = str(r.get("name") or "").strip()
        gender = str(r.get("gender") or "").strip().lower()
        community = str(r.get("community") or "").strip().upper()
        exam_month_year = str(r.get("exam_month_year") or "").strip()
        subjects = sorted(
            [
                {
                    "semester": str(s.get("semester") or "").strip(),
                    "code": str(s.get("code") or "").strip(),
                    "total": str(s.get("total") or "").strip(),
                    "result": str(s.get("result") or "").strip().upper(),
                }
                for s in r.get("subjects", [])
            ],
            key=lambda x: (x["semester"], x["code"], x["total"], x["result"]),
        )
        canonical.append({
            "reg": reg,
            "name": name,
            "gender": gender,
            "community": community,
            "exam_month_year": exam_month_year,
            "subjects": subjects,
        })

    canonical.sort(key=lambda x: (x["reg"], x["name"]))
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


class AcademicDataStore:
    """
    Normalized, indexed, read-only analytical store for a specific dataset version.
    Holds precomputed student totals (current semester, arrear, overall), O(1) lookup
    indexes, subject & semester aggregations, a shared DataFrame, and a query cache.
    """

    def __init__(self, raw_results: list[dict], dataset_version: str | None = None):
        self.raw_results = raw_results or []
        self.dataset_version = dataset_version or compute_dataset_version(self.raw_results)
        self.schema = AcademicSchema(self.raw_results, dataset_id=self.dataset_version)
        self.students: list[dict[str, Any]] = []
        self.df: pd.DataFrame = pd.DataFrame()
        self.reg_index: dict[str, dict[str, Any]] = {}
        self.name_index: dict[str, list[dict[str, Any]]] = {}
        self.subject_stats: dict[str, dict[str, Any]] = {}
        self.semester_stats: dict[str, dict[str, Any]] = {}
        self._query_cache: OrderedDict[str, Any] = OrderedDict()
        self._cache_lock = threading.Lock()
        self._max_cache_entries = 128

        self._build_store()

    def _build_store(self) -> None:
        if not self.raw_results:
            return

        core_codes = sorted(self.schema.core_subjects.keys())
        arrear_codes = sorted(self.schema.arrear_subjects.keys())
        all_codes = core_codes + [c for c in arrear_codes if c not in core_codes]

        raw_subject_data = {
            code: {"attempted": 0, "passed": 0, "failed": 0, "absent": 0, "incomplete": 0, "not_opted": 0, "marks": []}
            for code in all_codes
        }
        raw_semester_data: dict[int, dict[str, Any]] = {}
        processed_students: list[dict[str, Any]] = []

        for r in self.raw_results:
            name = str(r.get("name", "UNKNOWN")).strip()
            reg = str(r.get("register_no") or r.get("reg_no") or "UNKNOWN").strip()
            gender_raw = str(r.get("gender", "UNKNOWN")).strip()
            gender = gender_raw.capitalize() if gender_raw else "Unknown"
            community = str(r.get("community", "UNKNOWN")).strip().upper() or "UNKNOWN"

            core_marks: dict[str, Any] = {code: "-" for code in core_codes}
            current_sem_total = 0
            arrear_total = 0
            has_numeric_mark = False
            failed_core_subjects: list[dict[str, Any]] = []
            absent_core_subjects: list[dict[str, Any]] = []
            passed_core_subjects: list[dict[str, Any]] = []
            incomplete_core_subjects: list[dict[str, Any]] = []
            arrear_attempts: list[dict[str, Any]] = []
            absent_arrear_subjects: list[dict[str, Any]] = []
            failed_arrear_count = 0
            semesters_present: set[str] = set()
            semester_totals: dict[str, int] = {}

            for subj in r.get("subjects", []):
                code = str(subj.get("code", "")).strip()
                sem_str = str(subj.get("semester", "")).strip()
                sem_key = sem_str.upper()
                sem_val = roman_to_int(sem_str)
                total_mark = str(subj.get("total", "-")).strip()
                res = str(subj.get("result", "")).strip().upper()

                if sem_key:
                    semesters_present.add(sem_key)
                if sem_val > 0 and sem_val not in raw_semester_data:
                    raw_semester_data[sem_val] = {
                        "semester": sem_str or str(sem_val),
                        "semester_int": sem_val,
                        "attempted": 0,
                        "passed": 0,
                        "failed": 0,
                        "absent": 0,
                        "marks": [],
                        "students_seen": set(),
                    }

                is_absent = (
                    total_mark.upper() in ("AA", "ABSENT", "AB")
                    or res in ("AA", "ABSENT", "AB")
                )
                is_incomplete = (
                    not is_absent
                    and total_mark in ("-", "")
                    and res in ("WH", "WITHHELD", "INCOMPLETE", "PENDING", "NA", "N/A", "RA", "FAIL", "F", "U", "")
                )

                if code in core_codes:
                    core_marks[code] = total_mark
                    if is_absent:
                        absent_core_subjects.append({
                            "code": code,
                            "title": self.schema.core_subjects.get(code, code),
                        })
                        raw_subject_data[code]["absent"] += 1
                        raw_subject_data[code]["attempted"] += 1
                        if sem_val in raw_semester_data:
                            raw_semester_data[sem_val]["absent"] += 1
                            raw_semester_data[sem_val]["attempted"] += 1
                            raw_semester_data[sem_val]["students_seen"].add(reg)
                    elif is_incomplete:
                        incomplete_core_subjects.append({
                            "code": code,
                            "title": self.schema.core_subjects.get(code, code),
                            "result": res or "UNAVAILABLE",
                        })
                        raw_subject_data[code]["incomplete"] += 1
                    elif total_mark in ("-", ""):
                        raw_subject_data[code]["not_opted"] += 1
                    else:
                        try:
                            m_val = int(total_mark)
                            current_sem_total += m_val
                            has_numeric_mark = True
                            if sem_key:
                                semester_totals[sem_key] = semester_totals.get(sem_key, 0) + m_val
                            raw_subject_data[code]["attempted"] += 1
                            raw_subject_data[code]["marks"].append(m_val)
                            if sem_val in raw_semester_data:
                                raw_semester_data[sem_val]["attempted"] += 1
                                raw_semester_data[sem_val]["marks"].append(m_val)
                                raw_semester_data[sem_val]["students_seen"].add(reg)

                            is_pass = res == "PASS" or (res not in ("RA", "FAIL", "F", "U", "WH", "INCOMPLETE") and m_val >= 40)
                            if is_pass:
                                passed_core_subjects.append({
                                    "code": code,
                                    "title": self.schema.core_subjects.get(code, code),
                                    "marks": m_val,
                                })
                                raw_subject_data[code]["passed"] += 1
                                if sem_val in raw_semester_data:
                                    raw_semester_data[sem_val]["passed"] += 1
                            else:
                                failed_core_subjects.append({
                                    "code": code,
                                    "title": self.schema.core_subjects.get(code, code),
                                    "marks": m_val,
                                    "result": res or "RA",
                                })
                                raw_subject_data[code]["failed"] += 1
                                if sem_val in raw_semester_data:
                                    raw_semester_data[sem_val]["failed"] += 1
                        except ValueError:
                            incomplete_core_subjects.append({
                                "code": code,
                                "title": self.schema.core_subjects.get(code, code),
                                "result": total_mark or "UNAVAILABLE",
                            })
                            raw_subject_data[code]["incomplete"] += 1

                elif code in arrear_codes:
                    arrear_attempts.append({
                        "code": code,
                        "semester": sem_str,
                        "title": self.schema.arrear_subjects.get(code, code),
                        "total": total_mark,
                        "result": res,
                    })
                    if is_absent:
                        absent_arrear_subjects.append({
                            "code": code,
                            "title": self.schema.arrear_subjects.get(code, code),
                        })
                        raw_subject_data[code]["absent"] += 1
                        raw_subject_data[code]["attempted"] += 1
                        if sem_val in raw_semester_data:
                            raw_semester_data[sem_val]["absent"] += 1
                            raw_semester_data[sem_val]["attempted"] += 1
                            raw_semester_data[sem_val]["students_seen"].add(reg)
                    elif total_mark not in ("-", ""):
                        try:
                            m_val = int(total_mark)
                            arrear_total += m_val
                            if sem_key:
                                semester_totals[sem_key] = semester_totals.get(sem_key, 0) + m_val
                            raw_subject_data[code]["attempted"] += 1
                            raw_subject_data[code]["marks"].append(m_val)
                            if sem_val in raw_semester_data:
                                raw_semester_data[sem_val]["attempted"] += 1
                                raw_semester_data[sem_val]["marks"].append(m_val)
                                raw_semester_data[sem_val]["students_seen"].add(reg)
                            if res == "PASS":
                                raw_subject_data[code]["passed"] += 1
                                if sem_val in raw_semester_data:
                                    raw_semester_data[sem_val]["passed"] += 1
                            else:
                                failed_arrear_count += 1
                                raw_subject_data[code]["failed"] += 1
                                if sem_val in raw_semester_data:
                                    raw_semester_data[sem_val]["failed"] += 1
                        except ValueError:
                            pass

            no_subjects_recorded = len(r.get("subjects", [])) == 0
            has_incomplete_result = len(incomplete_core_subjects) > 0 or no_subjects_recorded
            all_core_passed = (
                len(failed_core_subjects) == 0
                and len(absent_core_subjects) == 0
                and not has_incomplete_result
                and len(passed_core_subjects) > 0
            )
            overall_total = current_sem_total + arrear_total
            total_arrear_backlog = len(failed_core_subjects) + len(arrear_attempts)

            student_record: dict[str, Any] = {
                "name": name,
                "register_no": reg,
                "gender": gender,
                "community": community,
                "semester": self.schema.current_semester_str.upper() if self.schema.current_semester_str in semesters_present else (sorted(semesters_present)[-1] if semesters_present else ""),
                "semesters_present": sorted(semesters_present),
                "semester_totals": semester_totals,
                "marks": core_marks,
                # Current-semester total preserved as `total` for backward compatibility
                "total": current_sem_total,
                "current_semester_total": current_sem_total,
                "arrear_total": arrear_total,
                "overall_total": overall_total,
                "has_numeric_mark": has_numeric_mark,
                "has_incomplete_result": has_incomplete_result,
                "passed_core_count": len(passed_core_subjects),
                "failed_core_subjects": failed_core_subjects,
                "failed_core_count": len(failed_core_subjects),
                "absent_core_subjects": absent_core_subjects,
                "absent_core_count": len(absent_core_subjects),
                "incomplete_core_subjects": incomplete_core_subjects,
                "incomplete_core_count": len(incomplete_core_subjects),
                "absent_arrear_subjects": absent_arrear_subjects,
                "absent_total_count": len(absent_core_subjects) + len(absent_arrear_subjects),
                "arrear_attempts": arrear_attempts,
                "arrear_attempt_count": len(arrear_attempts),
                "failed_arrear_count": failed_arrear_count,
                "total_backlog_count": total_arrear_backlog,
                "all_core_passed": all_core_passed,
            }
            for c, m in core_marks.items():
                student_record[f"marks.{c}"] = m

            processed_students.append(student_record)

        # Competition & Dense ranking by current-semester total (tie preservation)
        processed_students.sort(key=lambda s: (s["has_numeric_mark"], s["total"]), reverse=True)
        dense_counter = 0
        prev_key = None
        for i, s in enumerate(processed_students):
            cur_key = (s["has_numeric_mark"], s["total"])
            if i > 0 and cur_key == prev_key:
                s["rank"] = processed_students[i - 1]["rank"]
            else:
                s["rank"] = i + 1
            if cur_key != prev_key:
                dense_counter += 1
                prev_key = cur_key
            s["dense_rank"] = dense_counter

        self.students = processed_students
        self.df = pd.DataFrame(processed_students)

        # O(1) lookup indexes
        for s in processed_students:
            self.reg_index[s["register_no"].lower()] = s
            self.name_index.setdefault(s["name"].lower(), []).append(s)

        # Subject statistics
        for code, stats in raw_subject_data.items():
            att = stats["attempted"]
            passed = stats["passed"]
            m_list = stats["marks"]
            avg_m = round(statistics.mean(m_list), 2) if m_list else 0.0
            med_m = round(statistics.median(m_list), 2) if m_list else 0.0
            pass_p = round((passed / att) * 100, 2) if att > 0 else 0.0
            fail_p = round((stats["failed"] / att) * 100, 2) if att > 0 else 0.0
            title = self.schema.core_subjects.get(code) or self.schema.arrear_subjects.get(code, code)

            self.subject_stats[code] = {
                "code": code,
                "title": title,
                "is_core": code in core_codes,
                "attempted": att,
                "passed": passed,
                "failed": stats["failed"],
                "absent": stats["absent"],
                "incomplete": stats["incomplete"],
                "not_opted": stats["not_opted"],
                "pass_percentage": pass_p,
                "fail_percentage": fail_p,
                "avg_marks": avg_m,
                "median_marks": med_m,
                "max_marks": max(m_list) if m_list else 0,
                "min_marks": min(m_list) if m_list else 0,
            }

        # Per-semester statistics
        for sem_val in sorted(raw_semester_data.keys()):
            sd = raw_semester_data[sem_val]
            att = sd["attempted"]
            passed = sd["passed"]
            m_list = sd["marks"]
            pass_p = round((passed / att) * 100, 2) if att > 0 else 0.0
            self.semester_stats[sd["semester"].upper()] = {
                "semester": sd["semester"],
                "semester_int": sem_val,
                "student_count": len(sd["students_seen"]),
                "attempted": att,
                "passed": passed,
                "failed": sd["failed"],
                "absent": sd["absent"],
                "pass_percentage": pass_p,
                "avg_marks": round(statistics.mean(m_list), 2) if m_list else 0.0,
            }

    def get_cached_result(self, cache_key: str) -> Any | None:
        with self._cache_lock:
            if cache_key in self._query_cache:
                self._query_cache.move_to_end(cache_key)
                return self._query_cache[cache_key]
        return None

    def set_cached_result(self, cache_key: str, result: Any) -> None:
        with self._cache_lock:
            self._query_cache[cache_key] = result
            self._query_cache.move_to_end(cache_key)
            if len(self._query_cache) > self._max_cache_entries:
                self._query_cache.popitem(last=False)


class DataStoreRegistry:
    """Thread-safe LRU cache of AcademicDataStore instances keyed by dataset version."""

    def __init__(self, max_stores: int = 4):
        self._lock = threading.RLock()
        self._stores: OrderedDict[str, AcademicDataStore] = OrderedDict()
        self._file_cache: dict[str, tuple[int, int, str]] = {}
        self._max_stores = max_stores

    def get_or_create(self, raw_results: list[dict]) -> AcademicDataStore:
        version = compute_dataset_version(raw_results)
        with self._lock:
            if version in self._stores:
                self._stores.move_to_end(version)
                return self._stores[version]

            store = AcademicDataStore(raw_results, dataset_version=version)
            self._stores[version] = store
            self._stores.move_to_end(version)
            if len(self._stores) > self._max_stores:
                self._stores.popitem(last=False)
            return store

    def load_json_cached(self, file_path: str) -> AcademicDataStore:
        """Load JSON student results from disk only when file size/mtime changed."""
        abs_path = os.path.abspath(file_path)
        stat = os.stat(abs_path)
        sig = (stat.st_mtime_ns, stat.st_size)

        with self._lock:
            cached = self._file_cache.get(abs_path)
            if cached and (cached[0], cached[1]) == sig and cached[2] in self._stores:
                version = cached[2]
                self._stores.move_to_end(version)
                return self._stores[version]

        with open(abs_path, "r", encoding="utf-8") as f:
            payload = json.load(f)
        raw_results = payload.get("results", payload) if isinstance(payload, dict) else payload
        store = self.get_or_create(raw_results)

        with self._lock:
            self._file_cache[abs_path] = (sig[0], sig[1], store.dataset_version)
        return store

    def invalidate(self) -> None:
        with self._lock:
            self._stores.clear()
            self._file_cache.clear()


global_data_store_registry = DataStoreRegistry()
