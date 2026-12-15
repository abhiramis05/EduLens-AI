from flask import Flask, render_template, request, redirect, url_for, session, jsonify
from typing import Optional, Dict, Any, List, Tuple
from pathlib import Path
import os
import re
import math

import psycopg2
from psycopg2.extras import RealDictCursor

from schema.manifest_loader import SchemaManifest, SchemaManifestError
from sql.sql_validator import SQLValidator, SQLValidationError
from sql.sql_executor import SQLExecutor, SQLExecutionError
from auth.role_utils import normalize_role, RoleError
from sql.sql_scoper import SQLScoper, SQLScopingError

from llm.sql_prompt_builder import SQLPromptBuilder
from llm.gemini_client import GeminiClient, GeminiClientError
from sql.sql_autorepair import SQLAutoRepair
from llm.embedding_client import EmbeddingClient
from llm.trusted_sql_retriever import TrustedSQLRetriever
from llm.insights_narrator import InsightsNarrator


# ----------------------------
# Config
# ----------------------------
BASE_DIR = Path(__file__).resolve().parent
app = Flask(__name__, template_folder=str(BASE_DIR / "templates"))
app.secret_key = "dev-secret-key"  # demo only

DB_DSN = "dbname=education_analytics user=postgres password=postgres host=localhost port=5432"

PTA_MEETING_DATE = "2026-03-28"            # demo
TEACHER_ATTENDANCE_HARDCODED = "97%"       # demo

# Management hardcodes (demo)
MGMT_UNDERPERFORMING_SUBJECTS_HC = "2"
MGMT_ATTENDANCE_RISK_STUDENTS_HC = "2 students"
MGMT_TEACHERS_NEEDING_ATTENTION_HC = "None"


# -------- Demo subjects (1st sem, 6 subjects) --------
SEM1_SUBJECTS = [
    "English Language & Communication",
    "Mathematics I",
    "Programming Fundamentals (Python)",
    "Digital Electronics Basics",
    "Computer Fundamentals",
    "Environmental Studies",
]

# -------- Demo Question Bank (Calicut University style-ish) --------
TEST_QUESTION_BANK: Dict[str, list[str]] = {
    "English Language & Communication": [
        "Write a note on the importance of effective communication in academic settings.",
        "Explain the components of a formal letter with an example.",
        "Differentiate between skimming and scanning with suitable examples.",
        "Write a short essay on ‘The role of reading habits in student success’.",
        "Draft a paragraph describing your college using appropriate linking words.",
    ],
    "Mathematics I": [
        "Find the derivative of f(x)=x^3 + 5x^2 − 7x + 2.",
        "Evaluate ∫(2x + 3) dx and state the constant of integration.",
        "Solve the system of linear equations using matrix method: 2x+y=5, x−y=1.",
        "Find the determinant of a 3×3 matrix and explain its significance.",
        "Compute the limit: lim(x→0) (sin x)/x and state the result.",
    ],
    "Programming Fundamentals (Python)": [
        "Write a Python program to check whether a number is prime.",
        "Explain lists and tuples in Python with examples.",
        "Write a function to find the factorial of a number using recursion.",
        "Demonstrate file reading in Python (read a text file and count lines).",
        "Explain exception handling using try/except with an example.",
    ],
    "Digital Electronics Basics": [
        "Explain AND, OR, NOT gates with truth tables.",
        "Differentiate between combinational and sequential circuits.",
        "Explain the working of a multiplexer (4:1) with diagram/truth table.",
        "Write short notes on flip-flops and their applications.",
        "Explain binary to decimal conversion with an example.",
    ],
    "Computer Fundamentals": [
        "Explain the basic components of a computer system.",
        "Differentiate between RAM and ROM with use-cases.",
        "What is an operating system? List its major functions.",
        "Explain number systems and give examples of conversions.",
        "Write a note on software types: system software vs application software.",
    ],
    "Environmental Studies": [
        "Define ecosystem and explain its components.",
        "Write a note on renewable and non-renewable resources.",
        "Explain the causes and effects of air pollution.",
        "Describe the concept of biodiversity and its importance.",
        "Write short notes on climate change and mitigation strategies.",
    ],
}

STUDY_CARD_BANK: Dict[str, Dict[str, str]] = {
    "Programming Fundamentals (Python)": {
        "question": "What is the difference between a list and a tuple in Python?",
        "answer": "A list is mutable (can be changed) and written using []. A tuple is immutable (cannot be changed) and written using (). Lists are used for dynamic collections; tuples are used for fixed collections and can be slightly faster.",
    },
    "Mathematics I": {
        "question": "What is the derivative of x^n (where n is a constant)?",
        "answer": "Using the power rule: d/dx (x^n) = n·x^(n−1). Example: d/dx (x^5) = 5x^4.",
    },
    "English Language & Communication": {
        "question": "What is the purpose of a topic sentence in a paragraph?",
        "answer": "A topic sentence states the main idea of the paragraph and guides the reader on what the paragraph will discuss.",
    },
    "Digital Electronics Basics": {
        "question": "What is a truth table?",
        "answer": "A truth table lists all possible input combinations for a logic circuit and shows the corresponding output for each combination.",
    },
    "Computer Fundamentals": {
        "question": "What is the difference between hardware and software?",
        "answer": "Hardware is the physical part of a computer (CPU, RAM, keyboard). Software is the set of programs/instructions that run on hardware (OS, apps).",
    },
    "Environmental Studies": {
        "question": "What is biodiversity?",
        "answer": "Biodiversity refers to the variety of living organisms (plants, animals, microbes) in an ecosystem or on Earth, including genetic and species diversity.",
    },
}

INTERVIEW_QA: list[dict[str, str]] = [
    {"q": "Tell me about yourself.", "a": "I’m a student focused on building strong fundamentals and improving consistently. I enjoy learning through practice and I’m working on communication, problem-solving, and subject knowledge."},
    {"q": "What are your strengths?", "a": "I’m consistent with learning, I take feedback seriously, and I can break problems into smaller steps to solve them."},
    {"q": "What is one area you’re improving?", "a": "I’m improving my confidence in speaking and my speed in solving questions under time constraints."},
    {"q": "Why did you choose your course/stream?", "a": "I’m interested in understanding how systems work and I want a career where I can learn continuously and build practical skills."},
    {"q": "Describe a challenge you faced and how you handled it.", "a": "When I struggled with a topic, I made a plan: revised basics, practiced 10–15 problems daily, and asked doubts early. My scores improved."},
    {"q": "What is a database and why do we use it?", "a": "A database stores structured data so it can be searched, updated, and analyzed efficiently. It helps organize information reliably."},
    {"q": "What is the difference between SQL and a database?", "a": "A database is where data is stored. SQL is the language used to query and manage data inside many relational databases."},
    {"q": "Explain primary key and foreign key.", "a": "A primary key uniquely identifies a row in a table. A foreign key references a primary key in another table to create relationships."},
    {"q": "What is normalization (in simple terms)?", "a": "Normalization organizes data to reduce duplication and improve consistency by splitting data into related tables properly."},
    {"q": "Where do you see yourself improving in the next 6 months?", "a": "I want to improve my subject depth, solve more exam-style questions, and become confident explaining concepts clearly."},
]


# ----------------------------
# Init LLM/SQL pipeline
# ----------------------------
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
if not GEMINI_API_KEY:
    raise RuntimeError("GEMINI_API_KEY is not set")

SCHEMA_PATH = BASE_DIR / "config" / "schema_manifest_v2.json"
try:
    schema_manifest = SchemaManifest.load_from_file(SCHEMA_PATH)
except SchemaManifestError as e:
    raise RuntimeError(f"Failed to load schema manifest: {e}")

sql_validator = SQLValidator(schema_manifest)
sql_executor = SQLExecutor(DB_DSN)
sql_scoper = SQLScoper()

prompt_builder = SQLPromptBuilder()
gemini_client = GeminiClient()
insights_narrator = InsightsNarrator(gemini_client)
embedding_client = EmbeddingClient(api_key=GEMINI_API_KEY)

trusted_sql_retriever = TrustedSQLRetriever(
    db_dsn=DB_DSN,
    embedding_client=embedding_client,
    embeddings_table="trusted_sql_embeddings",
    registry_table="trusted_sql_registry",
)

sql_autorepair = SQLAutoRepair(
    gemini_client=gemini_client,
    sql_validator=sql_validator,
    schema_manifest=schema_manifest
)


# ----------------------------
# Helpers
# ----------------------------
def extract_sql(text: str) -> str:
    t = (text or "").strip()
    m = re.search(r"```(?:sql)?\s*([\s\S]*?)```", t, flags=re.IGNORECASE)
    if m:
        return m.group(1).strip()
    t2 = re.sub(r"^\s*sql\s*\n", "", t, flags=re.IGNORECASE)
    return t2.strip()


def is_logged_in() -> bool:
    return bool(session.get("user_id") and session.get("role"))


def require_role(*allowed: str) -> Optional[tuple[dict, int]]:
    if not is_logged_in():
        return ({"error": "Unauthorized"}, 401)
    try:
        role_norm = normalize_role(session["role"])
    except Exception:
        session.clear()
        return ({"error": "Unauthorized"}, 401)

    if role_norm not in allowed:
        return ({"error": "Forbidden", "details": f"Role '{role_norm}' cannot access this feature."}, 403)
    return None


def _run_select_safe(sql: str) -> Optional[list]:
    try:
        return sql_executor.execute_select(sql)
    except Exception as e:
        print("⚠️ DASHBOARD QUERY FAILED:", str(e))
        print("⚠️ SQL:", sql)
        return None


def _safe_first_value(rows: Any, key: str) -> Optional[Any]:
    if not rows:
        return None
    r0 = rows[0]
    if isinstance(r0, dict):
        return r0.get(key)
    return None


def _fmt_num(x: Any, decimals: int = 2) -> str:
    if x is None:
        return "—"
    try:
        v = float(x)
        return f"{v:.{decimals}f}"
    except Exception:
        return str(x)


def _is_worst_subject_question(q: str) -> bool:
    q = (q or "").lower()
    return (("least" in q) or ("lowest" in q) or ("worst" in q)) and ("subject" in q) and (("sgpa" in q) or ("marks" in q))


def _to_float(v: Any) -> Optional[float]:
    if v is None:
        return None
    if isinstance(v, bool):
        return None
    try:
        f = float(v)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except Exception:
        return None


def _prettify_key(k: str) -> str:
    k = (k or "").strip()
    k = k.replace("_", " ").strip()
    return k[:1].upper() + k[1:] if k else k


def _choose_label_and_metric_keys(rows: List[Dict[str, Any]]) -> Tuple[Optional[str], Optional[str]]:
    if not rows:
        return None, None

    keys = list(rows[0].keys())

    # Prefer human-readable label columns first
    label_priority = ["teacher_name", "student_name", "subject_name", "name", "subject", "teacher", "student"]
    label_key = None
    for cand in label_priority:
        for k in keys:
            if k.lower() == cand:
                label_key = k
                break
        if label_key:
            break

    # Candidate numeric metric keys (explicit business metrics)
    metric_priority = [
        "attendance_pct", "attendance_percentage", "avg_attendance_percentage",
        "avg_sgpa", "sgpa",
        "avg_marks", "total_marks_100", "avg_total_marks_100",
        "avg_internal_marks", "internal_marks",
        "count", "students_count"
    ]

    metric_key = None
    for cand in metric_priority:
        for k in keys:
            if k.lower() == cand:
                metric_key = k
                break
        if metric_key:
            break

    # If nothing obvious, pick the first numeric column that is NOT an id
    if metric_key is None:
        for k in keys:
            kl = k.lower()
            if kl == "id" or kl.endswith("_id"):
                continue
            if _to_float(rows[0].get(k)) is not None:
                metric_key = k
                break

    # If still none, allow id only as a last resort (we'll handle it as a list later)
    if metric_key is None:
        for k in keys:
            if _to_float(rows[0].get(k)) is not None:
                metric_key = k
                break

    # If no label found, try to choose a non-id string column as label
    if label_key is None:
        for k in keys:
            kl = k.lower()
            if kl == "id" or kl.endswith("_id"):
                continue
            v = rows[0].get(k)
            if isinstance(v, str) and v.strip():
                label_key = k
                break

    return label_key, metric_key


def _format_value_by_key(key: str, val: Any) -> str:
    if val is None:
        return "—"

    key_l = (key or "").lower()
    f = _to_float(val)

    if f is not None:
        # Attendance should show as percent even if column name isn't pct
        if "attendance" in key_l:
            return f"{f:.2f}%"

        if ("pct" in key_l) or ("percent" in key_l) or ("percentage" in key_l):
            return f"{f:.2f}%"

        if ("mark" in key_l) or ("score" in key_l) or ("sgpa" in key_l) or ("avg" in key_l):
            return f"{f:.2f}"

        if ("count" in key_l) or ("total" in key_l) or ("num" in key_l):
            if abs(f - round(f)) < 1e-9:
                return str(int(round(f)))

        return f"{f:.2f}"

    return str(val)


def _metric_phrase(metric_key: str) -> str:
    """
    Returns a clean noun phrase WITHOUT articles ("an/a").
    """
    k = (metric_key or "").lower()

    if k == "sgpa":
        return "SGPA"
    if "attendance" in k:
        return "average attendance"
    if "sgpa" in k:
        return "average SGPA"
    if ("mark" in k) or ("score" in k) or ("total_marks" in k):
        return "average marks"
    if ("count" in k) or ("students_count" in k):
        return "count"
    return _prettify_key(metric_key)


def generate_deterministic_insights(user_question: str, rows: List[Dict[str, Any]]) -> str:
    if not rows:
        return "No data found for this question."

    rows = [r for r in rows if isinstance(r, dict)]
    if not rows:
        return "No data found for this question."

    row_count = len(rows)
    keys = list(rows[0].keys())
    label_key, metric_key = _choose_label_and_metric_keys(rows)

    q = (user_question or "").lower()

    # Intent flags
    wants_list = any(w in q for w in ["which", "who", "list", "show", "teachers", "subjects", "teaching"])
    wants_bottom = any(w in q for w in ["least", "lowest", "worst", "bottom", "minimum", "min"])
    wants_top = any(w in q for w in ["highest", "top", "best", "maximum", "max", "most"])

    # Extremes: "most and least" / "highest and lowest"
    wants_extremes = (
        ("most" in q and ("least" in q or "lowest" in q or "minimum" in q or "min" in q))
        or (("highest" in q or "max" in q) and ("lowest" in q or "min" in q))
        or ("most and least" in q)
    )

    # ---------- SINGLE ROW ----------
    if row_count == 1:
        r0 = rows[0]

        name_val = None
        for name_k in ["student_name", "teacher_name", "subject_name", "name"]:
            if name_k in r0 and r0.get(name_k):
                name_val = r0.get(name_k)
                break

        # Do not summarize IDs as metrics
        if metric_key and metric_key in r0 and not (metric_key.lower().endswith("_id") or metric_key.lower() == "id"):
            metric_val = _format_value_by_key(metric_key, r0.get(metric_key))
            phrase = _metric_phrase(metric_key)
            if name_val:
                return f"{name_val} has a {phrase} of {metric_val}."
            return f"The result shows a {phrase} of {metric_val}."

        if name_val:
            return f"From the returned data: {name_val}."
        return "One result was returned."

    # ---------- MULTI ROW ----------
    # If subject_name and teacher_name exist, return mapping (best UX for that question)
    if ("subject_name" in keys) and ("teacher_name" in keys):
        pairs = []
        seen = set()
        for r in rows:
            s = (r.get("subject_name") or "").strip()
            t = (r.get("teacher_name") or "").strip()
            if not s or not t:
                continue
            k = (s, t)
            if k in seen:
                continue
            seen.add(k)
            pairs.append(k)

        if pairs:
            lines = ["From the returned data (Subject → Teacher):"]
            for i, (s, t) in enumerate(pairs[:10], start=1):
                lines.append(f"{i}) {s} → {t}")
            return "\n".join(lines)

    # If metric is an ID column, list entities instead of doing stats on IDs
    if metric_key and (metric_key.lower().endswith("_id") or metric_key.lower() == "id"):
        for col in ["teacher_name", "student_name", "subject_name", "name"]:
            if col in keys:
                seen = set()
                lines = ["From the returned data:"]
                for r in rows:
                    v = (r.get(col) or "").strip()
                    if not v or v in seen:
                        continue
                    seen.add(v)
                    lines.append(f"• {v}")
                    if len(seen) >= 10:
                        break
                return "\n".join(lines)

        # fallback
        lines = ["From the returned data:"]
        for r in rows[:10]:
            parts = []
            for k, v in r.items():
                if v is None:
                    continue
                parts.append(f"{_prettify_key(k)}: {v}")
            lines.append("• " + ", ".join(parts[:4]))
        return "\n".join(lines)

    # Normal numeric logic requires both label and metric
    if label_key and metric_key:
        phrase = _metric_phrase(metric_key)

        # Build items once
        items: List[Tuple[str, float, str]] = []
        for r in rows:
            lbl = r.get(label_key)
            num = _to_float(r.get(metric_key))
            if lbl is not None and num is not None:
                items.append((str(lbl), float(num), _format_value_by_key(metric_key, num)))

        if not items:
            # If we can't form (label, metric), fall back to listing label values
            if wants_list and label_key:
                seen = set()
                lines = ["From the returned data:"]
                for r in rows:
                    lbl = r.get(label_key)
                    if lbl is None:
                        continue
                    s = str(lbl).strip()
                    if not s or s in seen:
                        continue
                    seen.add(s)
                    lines.append(f"• {s}")
                    if len(seen) >= 10:
                        break
                return "\n".join(lines)
            return f"{row_count} rows were returned."

        # ✅ Extremes: most AND least (this must run BEFORE wants_list)
        if wants_extremes:
            max_val = max(x[1] for x in items)
            min_val = min(x[1] for x in items)

            top_names = [x[0] for x in items if abs(x[1] - max_val) < 1e-9]
            low_names = [x[0] for x in items if abs(x[1] - min_val) < 1e-9]

            top_fmt = _format_value_by_key(metric_key, max_val)
            low_fmt = _format_value_by_key(metric_key, min_val)

            top_part = ", ".join(top_names[:5])
            low_part = ", ".join(low_names[:5])

            return (
                f"Highest {phrase}: {top_part} — {top_fmt}\n"
                f"Lowest {phrase}: {low_part} — {low_fmt}"
            )

        # Listing-style question: list labels (only if NOT an extremes/top/bottom question)
        if wants_list and not wants_top and not wants_bottom and label_key:
            seen = set()
            lines = ["From the returned data:"]
            for r in rows:
                lbl = r.get(label_key)
                if lbl is None:
                    continue
                s = str(lbl).strip()
                if not s or s in seen:
                    continue
                seen.add(s)
                lines.append(f"• {s}")
                if len(seen) >= 10:
                    break
            return "\n".join(lines)

        # try to detect "how many" from question (optional)
        requested_n = None
        m = re.search(r"\b(\d+)\b", q)
        if m:
            try:
                requested_n = int(m.group(1))
            except Exception:
                requested_n = None

        # If question explicitly asks top/bottom, list ranked results (no avg/spread)
        if wants_bottom or wants_top:
            if wants_bottom:
                items_sorted = sorted(items, key=lambda x: x[1])
                heading = f"Lowest {phrase} (from returned results):"
            else:
                items_sorted = sorted(items, key=lambda x: x[1], reverse=True)
                heading = f"Highest {phrase} (from returned results):"

            n = min(len(items_sorted), requested_n or len(items_sorted))
            n = min(n, 5)

            lines = [heading]
            for i in range(n):
                lines.append(f"{i+1}) {items_sorted[i][0]} — {items_sorted[i][2]}")
            return "\n".join(lines)

        # Otherwise, generic summary
        top_item = max(items, key=lambda x: x[1])
        low_item = min(items, key=lambda x: x[1])

        avg_val = sum(x[1] for x in items) / len(items)
        avg_fmt = _format_value_by_key(metric_key, avg_val)

        spread = top_item[1] - low_item[1]
        key_l = metric_key.lower()
        if "attendance" in key_l or "pct" in key_l or "percent" in key_l:
            spread_fmt = f"{spread:.2f} percentage points"
        else:
            spread_fmt = _format_value_by_key(metric_key, spread)

        lines = []
        lines.append(f"{top_item[0]} has the highest {phrase} ({top_item[2]}).")
        lines.append(f"{low_item[0]} has the lowest {phrase} ({low_item[2]}).")
        lines.append(f"The average {phrase} across results is {avg_fmt}.")
        lines.append(f"The gap between highest and lowest is {spread_fmt}.")
        return "\n".join(lines)

    # If we cannot decide label/metric, return a minimal non-wrong statement
    return f"{row_count} rows were returned."


def fetch_user_for_login(user_id: str, password: str, role: str) -> Optional[Dict[str, Any]]:
    if not user_id or not password or not role:
        return None

    try:
        role_norm = normalize_role(role)
    except RoleError:
        return None

    sql = """
        SELECT user_id, password, role, linked_student_id, linked_teacher_id
        FROM users
        WHERE user_id = %s AND password = %s AND role = %s
        LIMIT 1
    """

    try:
        with psycopg2.connect(DB_DSN) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(sql, (user_id, password, role_norm))
                row = cur.fetchone()
                return dict(row) if row else None
    except Exception as e:
        print("❌ AUTH DB ERROR:", str(e))
        return None


def fetch_student_profile(student_id: int) -> Dict[str, str]:
    profile = {"student_name": "—", "email_id": "—"}
    q = f"""
    SELECT student_name, email_id
    FROM students
    WHERE student_id = {int(student_id)}
    LIMIT 1
    """
    rows = _run_select_safe(q)
    if rows:
        profile["student_name"] = str(rows[0].get("student_name") or "—")
        profile["email_id"] = str(rows[0].get("email_id") or "—")
    return profile


def fetch_teacher_profile(teacher_id: int) -> Dict[str, str]:
    profile = {"teacher_name": "—"}
    q = f"""
    SELECT teacher_name
    FROM teachers
    WHERE teacher_id = {int(teacher_id)}
    LIMIT 1
    """
    rows = _run_select_safe(q)
    if rows:
        profile["teacher_name"] = str(rows[0].get("teacher_name") or "—")
    return profile


def build_student_tiles(student_id: int) -> Dict[str, str]:
    tiles: Dict[str, str] = {
        "attendance_pct": "—",
        "avg_sgpa": "—",
        "best_subject": "—",
        "worst_subject": "—",
        "risk_status": "Unknown",
        "attendance_warning": "—",
    }

    q_att = f"""
    SELECT ROUND(AVG(attendance_percentage)::numeric, 2) AS attendance_pct
    FROM attendance
    WHERE student_id = {int(student_id)}
    """
    rows = _run_select_safe(q_att)
    att_val = _safe_first_value(rows, "attendance_pct") if rows is not None else None
    tiles["attendance_pct"] = _fmt_num(att_val, 2) if att_val is not None else "—"

    q_sg = f"""
    SELECT ROUND(AVG(sgpa)::numeric, 2) AS avg_sgpa
    FROM sgpa
    WHERE student_id = {int(student_id)}
    """
    rows = _run_select_safe(q_sg)
    sg_val = _safe_first_value(rows, "avg_sgpa") if rows is not None else None
    tiles["avg_sgpa"] = _fmt_num(sg_val, 2) if sg_val is not None else "—"

    q_best = f"""
    SELECT s.subject_name AS subject_name,
           ROUND(AVG(ss.total_marks_100)::numeric, 2) AS avg_marks
    FROM student_subject_total_marks ss
    JOIN subjects s ON s.subject_id = ss.subject_id
    WHERE ss.student_id = {int(student_id)}
    GROUP BY s.subject_name
    ORDER BY avg_marks DESC
    LIMIT 1
    """
    q_worst = f"""
    SELECT s.subject_name AS subject_name,
           ROUND(AVG(ss.total_marks_100)::numeric, 2) AS avg_marks
    FROM student_subject_total_marks ss
    JOIN subjects s ON s.subject_id = ss.subject_id
    WHERE ss.student_id = {int(student_id)}
    GROUP BY s.subject_name
    ORDER BY avg_marks ASC
    LIMIT 1
    """
    rows_best = _run_select_safe(q_best)
    rows_worst = _run_select_safe(q_worst)

    best = _safe_first_value(rows_best, "subject_name") if rows_best else None
    worst = _safe_first_value(rows_worst, "subject_name") if rows_worst else None
    tiles["best_subject"] = str(best) if best else "—"
    tiles["worst_subject"] = str(worst) if worst else "—"

    try:
        att = float(att_val) if att_val is not None else None
    except Exception:
        att = None
    try:
        sg = float(sg_val) if sg_val is not None else None
    except Exception:
        sg = None

    if att is None and sg is None:
        tiles["risk_status"] = "Unknown"
    else:
        needs_attention = False
        if att is not None and att < 75.0:
            needs_attention = True
        if sg is not None and sg < 6.5:
            needs_attention = True
        tiles["risk_status"] = "Needs attention" if needs_attention else "Good"

    tiles["attendance_warning"] = "—" if att is None else ("Warning" if att < 75.0 else "OK")
    return tiles


def build_teacher_tiles(teacher_id: int) -> Dict[str, str]:
    tiles: Dict[str, str] = {
        "classes_handled": "—",
        "avg_attendance_my_students": "—",
        "avg_sgpa_my_students": "—",
        "needs_attention_count": "—",
        "my_attendance_pct": TEACHER_ATTENDANCE_HARDCODED,
    }

    q_classes = f"""
    SELECT COUNT(*)::int AS classes_handled
    FROM teacher_subjects
    WHERE teacher_id = {int(teacher_id)}
    """
    rows = _run_select_safe(q_classes)
    v = _safe_first_value(rows, "classes_handled") if rows is not None else None
    tiles["classes_handled"] = str(v) if v is not None else "—"

    q_att = f"""
    SELECT ROUND(AVG(a.attendance_percentage)::numeric, 2) AS avg_attendance
    FROM attendance a
    WHERE a.subject_id IN (
      SELECT DISTINCT subject_id
      FROM teacher_subjects
      WHERE teacher_id = {int(teacher_id)}
    )
    """
    rows = _run_select_safe(q_att)
    v = _safe_first_value(rows, "avg_attendance") if rows is not None else None
    tiles["avg_attendance_my_students"] = _fmt_num(v, 2) if v is not None else "—"

    q_sg = f"""
    WITH my_students AS (
      SELECT DISTINCT ss.student_id
      FROM student_subjects ss
      WHERE ss.subject_id IN (
        SELECT DISTINCT subject_id
        FROM teacher_subjects
        WHERE teacher_id = {int(teacher_id)}
      )
    )
    SELECT ROUND(AVG(s.sgpa)::numeric, 2) AS avg_sgpa
    FROM sgpa s
    WHERE s.student_id IN (SELECT student_id FROM my_students)
    """
    rows = _run_select_safe(q_sg)
    v = _safe_first_value(rows, "avg_sgpa") if rows is not None else None
    tiles["avg_sgpa_my_students"] = _fmt_num(v, 2) if v is not None else "—"

    q_needs = f"""
    WITH my_students AS (
      SELECT DISTINCT ss.student_id
      FROM student_subjects ss
      WHERE ss.subject_id IN (
        SELECT DISTINCT subject_id
        FROM teacher_subjects
        WHERE teacher_id = {int(teacher_id)}
      )
    ),
    att AS (
      SELECT a.student_id, AVG(a.attendance_percentage) AS avg_att
      FROM attendance a
      WHERE a.student_id IN (SELECT student_id FROM my_students)
        AND a.subject_id IN (
          SELECT DISTINCT subject_id
          FROM teacher_subjects
          WHERE teacher_id = {int(teacher_id)}
        )
      GROUP BY a.student_id
    ),
    sg AS (
      SELECT s.student_id, AVG(s.sgpa) AS avg_sg
      FROM sgpa s
      WHERE s.student_id IN (SELECT student_id FROM my_students)
      GROUP BY s.student_id
    )
    SELECT COUNT(DISTINCT ms.student_id)::int AS needs_attention_count
    FROM my_students ms
    LEFT JOIN att ON att.student_id = ms.student_id
    LEFT JOIN sg  ON sg.student_id  = ms.student_id
    WHERE (att.avg_att IS NOT NULL AND att.avg_att < 75)
       OR (sg.avg_sg  IS NOT NULL AND sg.avg_sg  < 6.5)
    """
    rows = _run_select_safe(q_needs)
    v = _safe_first_value(rows, "needs_attention_count") if rows is not None else None
    tiles["needs_attention_count"] = str(v) if v is not None else "—"

    return tiles


def build_management_tiles() -> Dict[str, str]:
    tiles: Dict[str, str] = {
        "underperforming_students_count": "—",
        "underperforming_subjects_count": MGMT_UNDERPERFORMING_SUBJECTS_HC,
        "attendance_risk_pct": MGMT_ATTENDANCE_RISK_STUDENTS_HC,
        "teachers_needing_attention_count": MGMT_TEACHERS_NEEDING_ATTENTION_HC,
        "teacher_attendance_pct": TEACHER_ATTENDANCE_HARDCODED,
    }

    q_under_students = """
    WITH att AS (
      SELECT student_id, AVG(attendance_percentage) AS avg_att
      FROM attendance
      GROUP BY student_id
    ),
    sg AS (
      SELECT student_id, AVG(sgpa) AS avg_sg
      FROM sgpa
      GROUP BY student_id
    )
    SELECT COUNT(DISTINCT s.student_id)::int AS underperforming_students_count
    FROM students s
    LEFT JOIN att ON att.student_id = s.student_id
    LEFT JOIN sg  ON sg.student_id  = s.student_id
    WHERE (att.avg_att IS NOT NULL AND att.avg_att < 75)
       OR (sg.avg_sg  IS NOT NULL AND sg.avg_sg  < 6.5)
    """
    rows = _run_select_safe(q_under_students)
    v = _safe_first_value(rows, "underperforming_students_count") if rows is not None else None
    tiles["underperforming_students_count"] = str(v) if v is not None else "—"

    return tiles


# ----------------------------
# Registration (Student)
# ----------------------------
@app.route("/register/student", methods=["GET"])
def register_student_page():
    # Student registration page (no login required)
    return render_template("register.html", error=None)


@app.route("/register/student", methods=["POST"])
def register_student_submit():
    """
    Student self-registration.

    Rules (as requested):
    - Student enters teacher-provided IDs: student_id, course_id, college_id, state_id
    - student_id must be exactly MAX(student_id) + 1 in students table
    - If student_id already exists OR not equal to max+1 -> show 'Wrong Student ID.'
    - Insert into:
        students(student_id, student_name, email_id, course_id, college_id, state_id)
        users(user_id, password, role='student', linked_student_id=student_id)
    """

    student_id_raw = (request.form.get("student_id") or "").strip()
    course_id_raw = (request.form.get("course_id") or "").strip()
    college_id_raw = (request.form.get("college_id") or "").strip()
    state_id_raw = (request.form.get("state_id") or "").strip()

    user_id = (request.form.get("user_id") or "").strip()
    password = (request.form.get("password") or "").strip()

    student_name = (request.form.get("student_name") or "").strip()
    email_id = (request.form.get("email_id") or "").strip()

    try:
        student_id = int(student_id_raw)
        course_id = int(course_id_raw)
        college_id = int(college_id_raw)
        state_id = int(state_id_raw)
    except Exception:
        return render_template("register.html", error="Invalid ID values. Please check and try again.")

    if not user_id or not password or not student_name:
        return render_template("register.html", error="Please fill all required fields.")

    try:
        with psycopg2.connect(DB_DSN) as conn:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Prevent concurrent inserts affecting MAX(student_id)
                cur.execute("LOCK TABLE students IN EXCLUSIVE MODE;")

                cur.execute("SELECT COALESCE(MAX(student_id), 0) AS max_id FROM students;")
                row = cur.fetchone()

                if row is None:
                    raise RuntimeError("Failed to fetch MAX(student_id) from students (no row returned)")

                max_id = int(row["max_id"])
                expected_id = max_id + 1

                if student_id != expected_id:
                    return render_template("register.html", error="Wrong Student ID.")

                cur.execute("SELECT 1 FROM students WHERE student_id = %s LIMIT 1;", (student_id,))
                if cur.fetchone():
                    return render_template("register.html", error="Wrong Student ID.")

                cur.execute("SELECT 1 FROM users WHERE user_id = %s LIMIT 1;", (user_id,))
                if cur.fetchone():
                    return render_template("register.html", error="User ID already exists. Please choose another.")

                cur.execute(
                    """
                    INSERT INTO students (
                        student_id,
                        student_name,
                        email_id,
                        course_id,
                        college_id,
                        state_id
                    )
                    VALUES (%s, %s, %s, %s, %s, %s);
                    """,
                    (student_id, student_name, (email_id or None), course_id, college_id, state_id),
                )

                cur.execute(
                    """
                    INSERT INTO users (user_id, password, role, linked_student_id)
                    VALUES (%s, %s, %s, %s);
                    """,
                    (user_id, password, "student", student_id),
                )

        return redirect(url_for("login", role="student"))

    except Exception as e:
        print("❌ REGISTRATION ERROR:", str(e))
        return render_template("register.html", error="Registration failed. Please contact support.")


# ----------------------------
# Routes
# ----------------------------
@app.route("/", methods=["GET"])
def root():
    session.clear()
    return redirect(url_for("role_select_page"))


@app.route("/role-select", methods=["GET"])
def role_select_page():
    return render_template("role_select.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    role: Optional[str] = request.args.get("role") or request.form.get("role")
    if not role and request.method == "GET":
        return redirect(url_for("role_select_page"))

    error: Optional[str] = None

    if request.method == "POST":
        user_id = (request.form.get("user_id") or "").strip()
        password = (request.form.get("password") or "").strip()
        role_posted = (request.form.get("role") or "").strip()

        user_row = fetch_user_for_login(user_id=user_id, password=password, role=role_posted)
        if not user_row:
            error = "Invalid user id / password / role."
            return render_template("login.html", role=role, error=error)

        session.clear()
        session["user_id"] = user_row["user_id"]
        session["role"] = user_row["role"]
        session["linked_student_id"] = user_row.get("linked_student_id")
        session["linked_teacher_id"] = user_row.get("linked_teacher_id")

        return redirect(url_for("dashboard"))

    return render_template("login.html", role=role, error=error)


@app.route("/dashboard", methods=["GET"])
def dashboard():
    role = session.get("role")
    user_id = session.get("user_id")
    if not role or not user_id:
        session.clear()
        return redirect(url_for("role_select_page"))

    try:
        role_norm = normalize_role(role)
    except Exception:
        session.clear()
        return redirect(url_for("role_select_page"))

    tiles: Dict[str, str] = {}
    student_profile = {"student_name": "—", "email_id": "—"}
    teacher_profile = {"teacher_name": "—"}

    if role_norm in ("student", "parent"):
        sid = session.get("linked_student_id")
        if sid is not None:
            tiles = build_student_tiles(int(sid))
            student_profile = fetch_student_profile(int(sid))

    elif role_norm == "teacher":
        tid = session.get("linked_teacher_id")
        if tid is not None:
            tiles = build_teacher_tiles(int(tid))
            teacher_profile = fetch_teacher_profile(int(tid))
        else:
            tiles = {
                "classes_handled": "—",
                "avg_attendance_my_students": "—",
                "avg_sgpa_my_students": "—",
                "needs_attention_count": "—",
                "my_attendance_pct": TEACHER_ATTENDANCE_HARDCODED,
            }

    elif role_norm == "management":
        tiles = build_management_tiles()

    return render_template(
        "dashboard.html",
        role=role_norm,
        user_id=user_id,
        linked_student_id=session.get("linked_student_id"),
        linked_teacher_id=session.get("linked_teacher_id"),
        tiles=tiles,
        student_profile=student_profile,
        teacher_profile=teacher_profile,
        pta_meeting_date=PTA_MEETING_DATE,
    )


@app.route("/chat", methods=["GET"])
def chat():
    if not is_logged_in():
        return redirect(url_for("role_select_page"))

    mode = (request.args.get("mode") or "ask").strip().lower()

    if mode == "test":
        return render_template(
            "teacher_test.html",
            role=normalize_role(session["role"]),
            user_id=session["user_id"],
            subjects=SEM1_SUBJECTS,
        )

    if mode == "study":
        return render_template(
            "student_study.html",
            role=normalize_role(session["role"]),
            user_id=session["user_id"],
            subjects=SEM1_SUBJECTS,
        )

    if mode == "interview":
        return render_template(
            "student_interview.html",
            role=normalize_role(session["role"]),
            user_id=session["user_id"],
        )

    return render_template(
        "chat.html",
        role=normalize_role(session["role"]),
        user_id=session["user_id"],
        mode=mode,
    )


@app.route("/api/test-questions", methods=["POST"])
def api_test_questions():
    guard = require_role("teacher")
    if guard:
        return jsonify(guard[0]), guard[1]

    data = request.get_json(silent=True) or {}
    subject = (data.get("subject") or "").strip()
    if subject not in SEM1_SUBJECTS:
        return jsonify({"error": "Invalid subject"}), 400

    questions = TEST_QUESTION_BANK.get(subject) or [f"Write short notes on key concepts in {subject}." for _ in range(5)]
    return jsonify({"subject": subject, "questions": questions[:5]})


@app.route("/api/study-card", methods=["POST"])
def api_study_card():
    guard = require_role("student")
    if guard:
        return jsonify(guard[0]), guard[1]

    data = request.get_json(silent=True) or {}
    subject = (data.get("subject") or "").strip()
    if subject not in SEM1_SUBJECTS:
        return jsonify({"error": "Invalid subject"}), 400

    card = STUDY_CARD_BANK.get(subject) or {
        "question": f"Explain one important concept from {subject}.",
        "answer": f"Write a clear definition, then give a small example relevant to {subject}.",
    }
    return jsonify({"subject": subject, "question": card["question"], "answer": card["answer"]})


@app.route("/api/interview-prep", methods=["POST"])
def api_interview_prep():
    guard = require_role("student")
    if guard:
        return jsonify(guard[0]), guard[1]
    return jsonify({"questions": [x["q"] for x in INTERVIEW_QA], "answers": [x["a"] for x in INTERVIEW_QA]})


@app.route("/api/chat", methods=["POST"])
def api_chat():
    if not is_logged_in():
        return jsonify({"error": "Unauthorized"}), 401

    data: Dict[str, Any] = request.get_json(silent=True) or {}
    prompt = (data.get("prompt") or "").strip()
    if not prompt:
        return jsonify({"error": "Empty prompt"}), 400

    try:
        role_norm = normalize_role(session["role"])
    except RoleError as e:
        return jsonify({"error": "Invalid role", "details": str(e)}), 400

    if role_norm in ("student", "parent") and _is_worst_subject_question(prompt):
        sid = session.get("linked_student_id")
        if not sid:
            return jsonify({"error": "Missing linked_student_id"}), 400

        sql = f"""
        SELECT s.subject_name,
               ROUND(AVG(ss.total_marks_100)::numeric, 2) AS avg_marks
        FROM student_subject_total_marks ss
        JOIN subjects s ON s.subject_id = ss.subject_id
        WHERE ss.student_id = {int(sid)}
        GROUP BY s.subject_name
        ORDER BY avg_marks ASC
        LIMIT 1
        """
        try:
            rows = sql_executor.execute_select(sql)
        except Exception as e:
            return jsonify({"error": "SQL execution failed", "details": str(e)}), 500

        # --- LLM Narrated Insights (Primary) ---
        insights_source = "llm"
        try:
            insights = insights_narrator.narrate(prompt, rows)
        except GeminiClientError as e:
            print("⚠️ INSIGHTS NARRATION FAILED (GeminiClientError):", str(e))
            insights_source = "fallback"
            insights = generate_deterministic_insights(prompt, rows)
        
        return jsonify({"insights": insights, "data": rows, "insights_source": insights_source})

    try:
        top_examples = trusted_sql_retriever.get_top_k_examples(prompt, k=3)

        trusted_example_texts = []
        for x in top_examples:
            sql_ex = (x.get("sql_text") or "").strip()
            if sql_ex:
                trusted_example_texts.append(sql_ex)
            else:
                trusted_example_texts.append((x.get("embedding_text") or "").strip())
    except Exception:
        trusted_example_texts = []

    llm_prompt = prompt_builder.build(
        user_question=prompt,
        schema_manifest=schema_manifest,
        trusted_examples=trusted_example_texts
    )

    try:
        base_sql_raw = gemini_client.generate_sql(llm_prompt)
        print("\n===== GEMINI RAW START =====")
        print("TYPE:", type(base_sql_raw))
        raw_str = str(base_sql_raw)
        print("RAW_LEN:", len(raw_str))
        print("RAW_LAST_200:\n", raw_str[-200:])
        print("RAW_REPR_LAST_400:\n", repr(raw_str[-400:]))
        print("===== GEMINI RAW END =====\n")

        if base_sql_raw is None:
            raise RuntimeError("Gemini returned empty SQL (None)")

        base_sql = extract_sql(raw_str)

        print("\n===== AFTER extract_sql =====")
        print("SQL_LEN:", len(base_sql))
        print("SQL_LAST_200:\n", base_sql[-200:])
        print("===== END =====\n")

    except Exception as e:
        return jsonify({"error": "LLM unavailable", "details": str(e)}), 500

    try:
        sql_validator.validate(base_sql)
    except SQLValidationError as e:
        repaired_sql, did_repair = sql_autorepair.repair_once(
            user_question=prompt,
            original_sql=base_sql,
            validation_error=e
        )
        if not did_repair:
            return jsonify({"error": "SQL validation failed", "details": str(e)}), 400

        base_sql = extract_sql(str(repaired_sql))
        try:
            sql_validator.validate(base_sql)
        except SQLValidationError as e2:
            return jsonify({"error": "SQL validation failed after repair", "details": str(e2)}), 400

    try:
        scoped_user_id = str(session.get("linked_student_id") or session.get("user_id"))
        scoped_sql, scoped_params = sql_scoper.apply_scope(
            sql=base_sql,
            role=role_norm,
            user_id=scoped_user_id
        )
        
        scoped_sql = extract_sql(str(scoped_sql))
    except SQLScopingError as e:
        return jsonify({"error": "SQL scoping failed", "details": str(e)}), 400

    try:
        sql_validator.validate(scoped_sql)
    except SQLValidationError as e:
        return jsonify({"error": "SQL validation failed after scoping", "details": str(e)}), 400

    try:
        rows = sql_executor.execute_select(
            scoped_sql,
            params=scoped_params
        )
    except SQLExecutionError as e:
        return jsonify({"error": "SQL execution failed", "details": str(e)}), 500

    insights_source = "llm"
    try:
        insights = insights_narrator.narrate(prompt, rows)
    except GeminiClientError as e:
        print("⚠️ INSIGHTS NARRATION FAILED (GeminiClientError):", str(e))
        insights_source = "fallback"
        insights = generate_deterministic_insights(prompt, rows)
    
    return jsonify({"insights": insights, "data": rows, "insights_source": insights_source})


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("role_select_page"))


if __name__ == "__main__":
    app.run(debug=True)