import psycopg2
from psycopg2.extras import RealDictCursor
from typing import List, Dict, Any, Optional


class SQLExecutionError(Exception):
    pass


class SQLExecutor:
    """
    Executes validated, read-only SQL safely.

    Protections:
      - Read-only transaction
      - Statement timeout (server-side)
      - Server-side hard LIMIT wrapper
      - Supports psycopg2 params (pyformat: %(name)s)
    """

    def __init__(self, dsn: str, statement_timeout_ms: int = 5000):
        self.dsn = dsn
        self.statement_timeout_ms = int(statement_timeout_ms)

    def execute_select(
        self,
        sql: str,
        max_rows: int = 100,
        params: Optional[Dict[str, Any]] = None
    ) -> List[Dict[str, Any]]:
        if not sql or not sql.strip():
            raise SQLExecutionError("Empty SQL")

        max_rows = int(max_rows)
        if max_rows <= 0:
            max_rows = 100

        # Wrap to enforce server-side row cap regardless of what LLM returns
        wrapped_sql = f"""
            SELECT * FROM (
                {sql.rstrip().rstrip(";")}
            ) AS subquery
            LIMIT {max_rows}
        """

        try:
            with psycopg2.connect(self.dsn) as conn:
                conn.set_session(readonly=True)

                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(f"SET LOCAL statement_timeout = {self.statement_timeout_ms};")

                    if params:
                        cur.execute(wrapped_sql, params)
                    else:
                        cur.execute(wrapped_sql)

                    rows = cur.fetchall()
                    return list(rows)

        except Exception as e:
            raise SQLExecutionError(str(e)) from e