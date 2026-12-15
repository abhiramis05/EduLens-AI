import re
from typing import Dict, Set, Tuple, List, cast
from schema.manifest_loader import SchemaManifest


class SQLValidationError(Exception):
    """Raised when generated SQL violates validation rules."""
    pass


# ----------------------------
# Lightweight helpers
# ----------------------------
def _strip_sql_comments(sql: str) -> str:
    """
    Remove SQL comments to prevent bypassing keyword checks.
    - Removes /* ... */ block comments
    - Removes -- ... end-of-line comments
    """
    if not sql:
        return ""
    # block comments
    sql = re.sub(r"/\*[\s\S]*?\*/", " ", sql)
    # line comments
    sql = re.sub(r"--[^\n\r]*", " ", sql)
    return sql


def extract_cte_names(sql: str) -> Set[str]:
    """
    Extract CTE names from a SQL string.

    Supports:
      WITH cte1 AS (...),
           cte2 AS (...)
      SELECT ...

    Lightweight parser:
      - tracks parentheses depth
      - splits CTEs safely on commas at depth 0
      - stops at the main SELECT
    """
    if not sql:
        return set()

    sql = sql.strip()
    m = re.match(r"(?is)^\s*with\s+(recursive\s+)?", sql)
    if not m:
        return set()

    rest = sql[m.end():]

    parts: List[str] = []
    depth = 0
    start = 0
    i = 0

    while i < len(rest):
        ch = rest[i]

        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(depth - 1, 0)

        # Split CTEs by comma at top level
        if depth == 0 and ch == ",":
            parts.append(rest[start:i].strip())
            start = i + 1

        # Stop at main SELECT (start of query body)
        if depth == 0 and re.match(r"(?is)^\s*select\b", rest[i:]):
            last = rest[start:i].strip()
            if last:
                parts.append(last)
            break

        i += 1

    cte_names: Set[str] = set()

    for part in parts:
        part = part.lstrip(",").strip()
        if not part:
            continue

        # CTE name is the first identifier before AS or (
        m_name = re.match(
            r"(?is)^([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:\(|\s+as\b)",
            part
        )
        if m_name:
            cte_names.add(m_name.group(1).lower())

    return cte_names


# ----------------------------
# Validator
# ----------------------------
class SQLValidator:
    """
    Schema-aware SQL validator (v3).
    Enforces:
      - single-statement SELECT/WITH only
      - forbidden operations/keywords
      - no UNION/INTERSECT/EXCEPT
      - FROM required
      - table + column allow-list via schema manifest
      - join allow-list via schema manifest
      - conservative join-ON constraints (no non-equality join conditions)
      - wildcard restrictions (no SELECT * / table.*)
    Alias-aware and CTE-aware.
    """

    FORBIDDEN_KEYWORDS = {
        "insert", "update", "delete", "drop", "alter",
        "truncate", "create", "grant", "revoke",
        "copy", "call", "do", "execute", "vacuum", "analyze"
    }

    DANGEROUS_FUNCTIONS = {
        "pg_sleep",
        "pg_read_file",
        "pg_ls_dir",
        "current_setting",
        "pg_backend_pid",
    }

    SET_OPS = {"union", "intersect", "except"}

    # Conservative: disallow wildcard selects.
    DISALLOW_WILDCARDS = True

    # ------------------------------------------------------------
    # Extra allow-list for derived tables/views that are not in FK graph
    #
    # Why: intended_vs_received_internal_marks exists in schema columns,
    # but there are no FK edges for it in foreign_keys.csv, so SchemaManifest
    # can't validate joins from it automatically.
    # ------------------------------------------------------------
    EXTRA_ALLOWED_JOINS: Set[Tuple[str, str, str, str]] = {
        # intended_vs_received_internal_marks ↔ teacher_subjects mapping joins
        ("intended_vs_received_internal_marks", "subject_id", "teacher_subjects", "subject_id"),
        ("intended_vs_received_internal_marks", "college_id", "teacher_subjects", "college_id"),
        ("intended_vs_received_internal_marks", "course_id", "teacher_subjects", "course_id"),
        ("intended_vs_received_internal_marks", "academic_year", "teacher_subjects", "academic_year"),
        ("intended_vs_received_internal_marks", "semester", "teacher_subjects", "semester"),

        # Also allow direct joins to core entities (commonly needed)
        ("intended_vs_received_internal_marks", "student_id", "students", "student_id"),
        ("intended_vs_received_internal_marks", "subject_id", "subjects", "subject_id"),

        # student_subject_total_marks ↔ teacher_subjects mapping joins
        ("student_subject_total_marks", "subject_id", "teacher_subjects", "subject_id"),
        ("student_subject_total_marks", "college_id", "teacher_subjects", "college_id"),
        ("student_subject_total_marks", "course_id", "teacher_subjects", "course_id"),
        ("student_subject_total_marks", "academic_year", "teacher_subjects", "academic_year"),
        ("student_subject_total_marks", "semester", "teacher_subjects", "semester"),

        # Also allow direct joins to core entities (commonly needed)
        ("student_subject_total_marks", "student_id", "students", "student_id"),
        ("student_subject_total_marks", "subject_id", "subjects", "subject_id"),

        ("sgpa", "student_id", "student_subjects", "student_id"),

        ("student_subjects", "subject_id", "subjects", "subject_id"),
        ("student_subjects", "student_id", "students", "student_id"),

        ("sgpa", "college_id", "student_subjects", "college_id"),

        ("sgpa", "student_id", "student_subjects", "student_id"),
        ("sgpa", "college_id", "student_subjects", "college_id"),
        ("sgpa", "course_id", "student_subjects", "course_id"),
        ("sgpa", "academic_year", "student_subjects", "academic_year"),
        ("sgpa", "semester", "student_subjects", "semester"),
    }

    def __init__(self, schema: SchemaManifest):
        self.schema = schema

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------
    def validate(self, sql: str) -> None:
        """
        Validates SQL. Raises SQLValidationError if invalid.
        """
        if not sql or not str(sql).strip():
            raise SQLValidationError("Empty SQL")

        # Normalize & strip comments for safety checks
        original = str(sql)
        no_comments = _strip_sql_comments(original)

        # Keep a copy for some pattern checks
        sql_clean = no_comments.strip()

        # Lowercased for keyword checks/parsing
        sql_l = sql_clean.lower()

        self._check_statement_type(sql_l)
        self._check_single_statement(sql_l)
        self._check_forbidden_keywords(sql_l)
        self._check_set_operations(sql_l)
        self._check_requires_from(sql_l)

        if self.DISALLOW_WILDCARDS:
            self._check_no_wildcards(sql_l)

        # Extract CTE names first
        cte_names = extract_cte_names(sql_l)

        # Alias-aware extraction
        tables, alias_map = self._extract_tables_and_aliases(sql_l)

        # Allow CTEs as valid "tables" for this query
        allowed_tables = set(self.schema.tables.keys()) | cte_names

        self._check_tables(tables, allowed_tables)

        columns = self._extract_columns(sql_l, alias_map)
        self._check_columns(columns, cte_names)

        joins = self._extract_joins(sql_l, alias_map)
        self._check_joins(joins, cte_names)

        # Conservative ON-clause validation: disallow non-equality joins
        self._check_join_on_clauses(sql_l)

    # ------------------------------------------------------------------
    # Core validation rules
    # ------------------------------------------------------------------
    def _check_statement_type(self, sql_l: str) -> None:
        if not (sql_l.startswith("select") or sql_l.startswith("with")):
            raise SQLValidationError("Only SELECT or WITH queries are allowed")

    def _check_single_statement(self, sql_l: str) -> None:
        """
        Enforce single statement:
        - allow 0 or 1 trailing semicolon
        - disallow semicolons elsewhere
        """
        s = sql_l.strip()

        # Remove ONE trailing semicolon for checking internal semicolons
        if s.endswith(";"):
            s2 = s[:-1].rstrip()
        else:
            s2 = s

        if ";" in s2:
            raise SQLValidationError("Multiple SQL statements are not allowed")

    def _check_forbidden_keywords(self, sql_l: str) -> None:
        for keyword in self.FORBIDDEN_KEYWORDS:
            if re.search(rf"\b{keyword}\b", sql_l):
                raise SQLValidationError(f"Forbidden SQL operation detected: {keyword}")

        for func in self.DANGEROUS_FUNCTIONS:
            if re.search(rf"\b{func}\s*\(", sql_l):
                raise SQLValidationError(f"Forbidden function detected: {func}")

    def _check_set_operations(self, sql_l: str) -> None:
        for op in self.SET_OPS:
            if re.search(rf"\b{op}\b", sql_l):
                raise SQLValidationError(f"Set operations are not allowed: {op.upper()}")

    def _check_requires_from(self, sql_l: str) -> None:
        """
        Require FROM somewhere in the main query.
        This blocks 'SELECT 1' style queries which can be used as probes.
        """
        if not re.search(r"\bfrom\b", sql_l):
            raise SQLValidationError("Query must include a FROM clause")

    def _check_no_wildcards(self, sql_l: str) -> None:
        """
        Disallow:
          - SELECT *
          - SELECT DISTINCT *
          - table.*
        """
        # SELECT * / SELECT DISTINCT *
        if re.search(r"(?is)\bselect\s+(distinct\s+)?\*\b", sql_l):
            raise SQLValidationError("Wildcard SELECT * is not allowed")

        # table.*
        if re.search(r"(?is)\b[a-zA-Z_][a-zA-Z0-9_]*\s*\.\s*\*\b", sql_l):
            raise SQLValidationError("Wildcard table.* is not allowed")

    def _check_tables(self, tables: Set[str], allowed_tables: Set[str]) -> None:
        for table in tables:
            if table not in allowed_tables:
                raise SQLValidationError(f"Unauthorized table referenced: {table}")

    def _check_columns(self, columns: Set[Tuple[str, str]], cte_names: Set[str]) -> None:
        """
        columns: {(real_table, column)}
        Skip column validation for CTEs (they are derived).
        """
        for table, column in columns:
            if table in cte_names:
                continue
            if not self.schema.has_column(table, column):
                raise SQLValidationError(f"Unauthorized column referenced: {table}.{column}")

    def _is_extra_allowed_join(self, lt: str, lc: str, rt: str, rc: str) -> bool:
        """
        Extra allow-list join check (symmetric).
        """
        key1 = (lt, lc, rt, rc)
        key2 = (rt, rc, lt, lc)
        return key1 in self.EXTRA_ALLOWED_JOINS or key2 in self.EXTRA_ALLOWED_JOINS

    def _check_joins(self, joins: Set[Tuple[str, str, str, str]], cte_names: Set[str]) -> None:
        """
        joins: {(left_real_table, left_column, right_real_table, right_column)}
        Skip join validation when either side is a CTE.
        """
        for lt, lc, rt, rc in joins:
            if lt in cte_names or rt in cte_names:
                continue

            # Allow explicit joins for derived tables/views not covered by FK graph
            if self._is_extra_allowed_join(lt, lc, rt, rc):
                continue

            if not self.schema.is_valid_join(lt, lc, rt, rc):
                raise SQLValidationError(f"Unauthorized join condition: {lt}.{lc} = {rt}.{rc}")

    def _check_join_on_clauses(self, sql_l: str) -> None:
        """
        Conservative enforcement:
        - For each JOIN ... ON <expr>, disallow ON expressions containing
          non-equality join operators like >, <, !=, LIKE, IN, BETWEEN, EXISTS, etc.
        - Require at least one qualified equality predicate inside ON.
        """
        # Quick exit: no JOIN
        if not re.search(r"\bjoin\b", sql_l):
            return

        on_segments = re.findall(
            r"(?is)\bjoin\b[\s\S]*?\bon\b\s*([\s\S]*?)(?=(\bjoin\b|\bwhere\b|\bgroup\s+by\b|\bhaving\b|\border\s+by\b|\blimit\b|\boffset\b|$))",
            sql_l
        )

        for seg, _ in on_segments:
            on_expr = " ".join(seg.split()).strip().lower()
            if not on_expr:
                raise SQLValidationError("JOIN clause missing ON condition")

            forbidden_in_on = [
                "<>", "!=", "<=", ">=", "<", ">",  # comparisons
                " like ", " ilike ", " similar to ",  # pattern
                " in ", " between ", " exists ",       # set/subquery
            ]
            for token in forbidden_in_on:
                if token in on_expr:
                    raise SQLValidationError("Only equality join conditions are allowed in ON clauses")

            if not re.search(
                r"(?is)[a-zA-Z_][a-zA-Z0-9_]*\.[a-zA-Z_][a-zA-Z0-9_]*\s*=\s*[a-zA-Z_][a-zA-Z0-9_]*\.[a-zA-Z_][a-zA-Z0-9_]*",
                on_expr
            ):
                raise SQLValidationError("JOIN ON must contain at least one qualified equality predicate")

    # ------------------------------------------------------------------
    # SQL parsing helpers (alias-aware)
    # ------------------------------------------------------------------
    def _extract_tables_and_aliases(self, sql_l: str) -> Tuple[Set[str], Dict[str, str]]:
        pattern = r"(from|join)\s+([a-zA-Z_][a-zA-Z0-9_]*)(?:\s+(?:as\s+)?([a-zA-Z_][a-zA-Z0-9_]*))?"
        matches = re.findall(pattern, sql_l)

        real_tables: Set[str] = set()
        alias_map: Dict[str, str] = {}

        for _, table, alias in matches:
            table = table.lower()
            real_tables.add(table)
            alias_map[table] = table
            if alias:
                alias_map[alias.lower()] = table

        return real_tables, alias_map

    def _extract_columns(self, sql_l: str, alias_map: Dict[str, str]) -> Set[Tuple[str, str]]:
        raw = re.findall(
            r"([a-zA-Z_][a-zA-Z0-9_]*)\.([a-zA-Z_][a-zA-Z0-9_]*)",
            sql_l
        )

        matches: List[Tuple[str, str]] = cast(List[Tuple[str, str]], raw)

        resolved: Set[Tuple[str, str]] = set()
        for table_or_alias, col in matches:
            table_or_alias = table_or_alias.lower()
            col = col.lower()
            real_table = alias_map.get(table_or_alias, table_or_alias)
            resolved.add((real_table, col))

        return resolved

    def _extract_joins(self, sql_l: str, alias_map: Dict[str, str]) -> Set[Tuple[str, str, str, str]]:
        raw = re.findall(
            r"([a-zA-Z_][a-zA-Z0-9_]*)\.([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*"
            r"([a-zA-Z_][a-zA-Z0-9_]*)\.([a-zA-Z_][a-zA-Z0-9_]*)",
            sql_l
        )

        matches: List[Tuple[str, str, str, str]] = cast(List[Tuple[str, str, str, str]], raw)

        resolved: Set[Tuple[str, str, str, str]] = set()
        for lt, lc, rt, rc in matches:
            lt = lt.lower()
            rt = rt.lower()
            lc = lc.lower()
            rc = rc.lower()
            lt_real = alias_map.get(lt, lt)
            rt_real = alias_map.get(rt, rt)
            resolved.add((lt_real, lc, rt_real, rc))

        return resolved