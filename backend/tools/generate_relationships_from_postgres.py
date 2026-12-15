import json
import os
from pathlib import Path
from typing import List, Dict, Any, Set, Tuple

# Requires: pip install psycopg2-binary
import psycopg2


def fetch_foreign_keys(conn) -> List[Dict[str, str]]:
    """
    Returns FK relationships as:
      from_table, from_column, to_table, to_column
    """
    sql = """
    SELECT
        tc.table_name  AS from_table,
        kcu.column_name AS from_column,
        ccu.table_name AS to_table,
        ccu.column_name AS to_column
    FROM information_schema.table_constraints AS tc
    JOIN information_schema.key_column_usage AS kcu
      ON tc.constraint_name = kcu.constraint_name
     AND tc.table_schema = kcu.table_schema
    JOIN information_schema.constraint_column_usage AS ccu
      ON ccu.constraint_name = tc.constraint_name
     AND ccu.table_schema = tc.table_schema
    WHERE tc.constraint_type = 'FOREIGN KEY'
      AND tc.table_schema = 'public'
    ORDER BY from_table, from_column;
    """
    with conn.cursor() as cur:
        cur.execute(sql)
        rows = cur.fetchall()

    out = []
    for ft, fc, tt, tc in rows:
        out.append(
            {"from_table": ft, "from_column": fc, "to_table": tt, "to_column": tc}
        )
    return out


def normalize_key(r: Dict[str, Any]) -> Tuple[str, str, str, str]:
    return (r["from_table"], r["from_column"], r["to_table"], r["to_column"])


def main():
    manifest_path = Path("backend/config/schema_manifest_v2.json")
    if not manifest_path.exists():
        raise SystemExit(f"Manifest not found: {manifest_path}")

    dsn = os.environ.get("EDULENS_PG_DSN")
    if not dsn:
        raise SystemExit(
            "Set EDULENS_PG_DSN env var.\n"
            "Example:\n"
            '  setx EDULENS_PG_DSN "host=localhost dbname=education_analytics user=postgres password=postgres port=5432"\n'
            "Then open a NEW terminal and run again."
        )

    raw = json.loads(manifest_path.read_text(encoding="utf-8"))
    relationships: List[Dict[str, Any]] = raw.get("relationships", [])
    existing: Set[Tuple[str, str, str, str]] = set()

    for r in relationships:
        if all(k in r for k in ("from_table", "from_column", "to_table", "to_column")):
            existing.add(normalize_key(r))
            # also reverse direction considered allowed by your loader, but keep canonical storage
        # else leave malformed entries alone (manifest validation will catch those)

    with psycopg2.connect(dsn) as conn:
        fks = fetch_foreign_keys(conn)

    added = 0
    for fk in fks:
        key = normalize_key(fk)
        if key in existing:
            continue

        relationships.append(
            {
                **fk,
                "type": "many-to-one",
                "description": f'{fk["from_table"]}.{fk["from_column"]} references {fk["to_table"]}.{fk["to_column"]}',
            }
        )
        existing.add(key)
        added += 1

    raw["relationships"] = relationships

    out_path = Path("backend/config/schema_manifest_v2.generated.json")
    out_path.write_text(json.dumps(raw, indent=2, ensure_ascii=False), encoding="utf-8")

    print(f"Done. Added {added} relationships.")
    print(f"Wrote: {out_path}")
    print("If it looks good, replace schema_manifest_v2.json with the generated file.")


if __name__ == "__main__":
    main()