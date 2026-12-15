import json
import math
from typing import Any, Dict, List, Optional, Tuple

import psycopg2
import psycopg2.extras

from llm.embedding_client import EmbeddingClient, EmbeddingClientError


class TrustedSQLRetrieverError(Exception):
    pass


def _cosine_similarity(a: List[float], b: List[float]) -> float:
    if not a or not b or len(a) != len(b):
        return -1.0

    dot = 0.0
    norm_a = 0.0
    norm_b = 0.0

    for x, y in zip(a, b):
        dot += x * y
        norm_a += x * x
        norm_b += y * y

    denom = (math.sqrt(norm_a) * math.sqrt(norm_b)) + 1e-12
    return dot / denom


class TrustedSQLRetriever:
    """
    Retrieves top-K trusted SQL examples using cosine similarity.

    Expected tables:
      trusted_sql_embeddings(
        trusted_sql_id TEXT PRIMARY KEY,
        embedding      JSONB or TEXT (JSON array),
        embedding_text TEXT NOT NULL
      )

      trusted_sql_registry(
        trusted_sql_id TEXT PRIMARY KEY,
        sql_text       TEXT NOT NULL
      )
    """

    def __init__(
        self,
        db_dsn: str,
        embedding_client: EmbeddingClient,
        embeddings_table: str = "trusted_sql_embeddings",
        registry_table: str = "trusted_sql_registry",
    ) -> None:
        self.db_dsn = db_dsn
        self.embedding_client = embedding_client
        self.embeddings_table = embeddings_table
        self.registry_table = registry_table

    def get_top_k_examples(self, user_question: str, k: int = 3) -> List[Dict[str, Any]]:
        """
        Returns list of dicts:
        [{
          trusted_sql_id,
          embedding_text,
          sql_text,
          score
        }, ...]
        """
        user_question = (user_question or "").strip()
        if not user_question:
            return []

        try:
            query_vec = self.embedding_client.embed(user_question)
        except EmbeddingClientError:
            return []

        rows = self._fetch_all_embeddings_with_sql()

        scored: List[Tuple[float, Dict[str, Any]]] = []
        for r in rows:
            emb = r.get("embedding_vector")
            if not emb:
                continue
            score = _cosine_similarity(query_vec, emb)
            scored.append((score, r))

        scored.sort(key=lambda x: x[0], reverse=True)
        top = scored[: max(0, k)]

        # Debug (keep if you want)
        print("DEBUG retriever: trusted rows fetched =", len(rows))
        print("DEBUG retriever: query vector length =", len(query_vec))
        if rows and rows[0].get("embedding_vector"):
            print("DEBUG retriever: first trusted vector length =", len(rows[0]["embedding_vector"]))

        for score, item in top[:5]:
            print("DEBUG retriever top:", item["trusted_sql_id"], "score=", round(score, 4))

        return [
            {
                "trusted_sql_id": item.get("trusted_sql_id"),
                "embedding_text": (item.get("embedding_text") or ""),
                "sql_text": (item.get("sql_text") or ""),
                "score": round(score, 4),
            }
            for score, item in top
        ]

    # -------------------- internal --------------------

    def _fetch_all_embeddings_with_sql(self) -> List[Dict[str, Any]]:
        """
        Fetch all rows where embedding is present, and bring sql_text from registry.
        Supports embedding stored as JSONB or TEXT(JSON string).
        """
        sql = f"""
            SELECT e.trusted_sql_id,
                   e.embedding,
                   e.embedding_text,
                   r.sql_text
            FROM {self.embeddings_table} e
            LEFT JOIN {self.registry_table} r
              ON r.trusted_sql_id = e.trusted_sql_id
            WHERE e.embedding IS NOT NULL
        """

        try:
            conn = psycopg2.connect(self.db_dsn)
            cur = conn.cursor(cursor_factory=psycopg2.extras.RealDictCursor)
            cur.execute(sql)
            raw_rows = cur.fetchall()
            cur.close()
            conn.close()
        except Exception as e:
            raise TrustedSQLRetrieverError(f"Failed to read trusted SQL embeddings: {e}") from e

        parsed: List[Dict[str, Any]] = []
        for r in raw_rows:
            emb_raw = r.get("embedding")
            emb_vec = self._parse_embedding(emb_raw)

            parsed.append(
                {
                    "trusted_sql_id": r.get("trusted_sql_id"),
                    "embedding_text": r.get("embedding_text") or "",
                    "sql_text": r.get("sql_text") or "",
                    "embedding_vector": emb_vec,
                }
            )
        return parsed

    def _parse_embedding(self, emb_raw: Any) -> Optional[List[float]]:
        if emb_raw is None:
            return None

        if isinstance(emb_raw, list):
            try:
                return [float(x) for x in emb_raw]
            except Exception:
                return None

        if isinstance(emb_raw, str):
            try:
                data = json.loads(emb_raw)
                if isinstance(data, list):
                    return [float(x) for x in data]
            except Exception:
                return None

        return None