import json
from pathlib import Path
from typing import Dict, List, Set, Any, Tuple, Optional


class SchemaManifestError(Exception):
    """Raised when the schema manifest is invalid or cannot be loaded."""
    pass


class SchemaManifest:
    """
    Typed, validated representation of the schema manifest.

    Upgrade:
    - Still strict allow-list via manifest relationships
    - Adds SAFE fallback joins for common dimension tables to reduce manual relationship maintenance
    """

    # Dimension tables and their canonical PKs (safe join targets)
    _DIMENSION_PKS: Tuple[Tuple[str, str], ...] = (
        ("students", "student_id"),
        ("subjects", "subject_id"),
        ("teachers", "teacher_id"),
        ("colleges", "college_id"),
        ("courses", "course_id"),
        ("universities", "university_id"),
        ("states", "state_id"),
        ("departments", "department_id"),
        ("hostels", "hostel_id"),
        ("activities", "activity_id"),
    )

    def __init__(self, raw: Dict[str, Any]):
        self._raw = raw

        # ---- Required sections ----
        self.version: str = self._require_str("version")
        self.database: str = self._require_str("database")

        self.tables: Dict[str, Dict[str, Any]] = self._require_dict("tables")
        self.relationships: List[Dict[str, Any]] = self._require_list("relationships")

        # ---- Optional sections ----
        self.metrics: Dict[str, Dict[str, Any]] = raw.get("metrics", {})
        self.semantic_rules: List[Dict[str, Any]] = raw.get("semantic_rules", [])

        # ---- Derived / normalized ----
        self._table_names: Set[str] = set(self.tables.keys())
        self._table_columns: Dict[str, Set[str]] = self._build_table_columns()
        self._relationship_index: Set[tuple] = self._build_relationship_index()
        self._dimension_pk_index: Set[tuple] = self._build_dimension_pk_index()

    # ------------------------------------------------------------------
    # Construction helpers
    # ------------------------------------------------------------------

    @classmethod
    def load_from_file(cls, path: Path) -> "SchemaManifest":
        if not path.exists():
            raise SchemaManifestError(f"Schema manifest not found: {path}")

        try:
            with path.open("r", encoding="utf-8") as f:
                raw = json.load(f)
        except json.JSONDecodeError as e:
            raise SchemaManifestError(f"Invalid JSON in schema manifest: {e}") from e

        return cls(raw)

    # ------------------------------------------------------------------
    # Validation helpers
    # ------------------------------------------------------------------

    def _require_str(self, key: str) -> str:
        value = self._raw.get(key)
        if not isinstance(value, str) or not value.strip():
            raise SchemaManifestError(f"Manifest key '{key}' must be a non-empty string")
        return value

    def _require_dict(self, key: str) -> Dict[str, Any]:
        value = self._raw.get(key)
        if not isinstance(value, dict):
            raise SchemaManifestError(f"Manifest key '{key}' must be a dictionary")
        return value

    def _require_list(self, key: str) -> List[Any]:
        value = self._raw.get(key)
        if not isinstance(value, list):
            raise SchemaManifestError(f"Manifest key '{key}' must be a list")
        return value

    def _build_table_columns(self) -> Dict[str, Set[str]]:
        table_columns: Dict[str, Set[str]] = {}

        for table_name, table_def in self.tables.items():
            columns = table_def.get("columns")
            if not isinstance(columns, dict):
                raise SchemaManifestError(
                    f"Table '{table_name}' must define a 'columns' dictionary"
                )
            table_columns[table_name] = set(columns.keys())

        return table_columns

    def _build_relationship_index(self) -> Set[tuple]:
        """
        Builds a normalized set of allowed join tuples:
        (from_table, from_column, to_table, to_column)
        """
        index: Set[tuple] = set()

        for rel in self.relationships:
            try:
                ft = rel["from_table"]
                fc = rel["from_column"]
                tt = rel["to_table"]
                tc = rel["to_column"]
            except KeyError as e:
                raise SchemaManifestError(
                    f"Invalid relationship entry (missing key): {rel}"
                ) from e

            index.add((ft, fc, tt, tc))
            index.add((tt, tc, ft, fc))  # allow reverse join direction

        return index

    def _build_dimension_pk_index(self) -> Set[tuple]:
        """
        Build allowed join tuples for safe dimension PK joins even if relationships list misses them.
        Only includes joins that are actually possible (both tables/columns exist in manifest).
        """
        dim_index: Set[tuple] = set()
        dim_pairs = list(self._DIMENSION_PKS)

        for dim_table, dim_pk in dim_pairs:
            if dim_table not in self._table_names:
                continue
            if not self.has_column(dim_table, dim_pk):
                continue

            # allow any_table.dim_pk = dim_table.dim_pk if any_table has dim_pk
            for any_table in self._table_names:
                if any_table == dim_table:
                    continue
                if self.has_column(any_table, dim_pk):
                    dim_index.add((any_table, dim_pk, dim_table, dim_pk))
                    dim_index.add((dim_table, dim_pk, any_table, dim_pk))

        return dim_index

    # ------------------------------------------------------------------
    # Public query helpers (USED BY VALIDATOR)
    # ------------------------------------------------------------------

    def has_table(self, table_name: str) -> bool:
        return table_name in self._table_names

    def has_column(self, table_name: str, column_name: str) -> bool:
        return (
            table_name in self._table_columns
            and column_name in self._table_columns[table_name]
        )

    def is_valid_join(
        self,
        left_table: str,
        left_column: str,
        right_table: str,
        right_column: str,
    ) -> bool:
        # 1) strict allow-list first
        if (left_table, left_column, right_table, right_column) in self._relationship_index:
            return True

        # 2) safe dimension PK fallback (reduces manual relationship additions)
        if (left_table, left_column, right_table, right_column) in self._dimension_pk_index:
            return True

        return False

    def get_table_names(self) -> Set[str]:
        return set(self._table_names)

    def get_columns_for_table(self, table_name: str) -> Set[str]:
        if table_name not in self._table_columns:
            raise SchemaManifestError(f"Unknown table: {table_name}")
        return set(self._table_columns[table_name])