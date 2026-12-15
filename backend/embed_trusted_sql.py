import json
import os
import psycopg2
from llm.embedding_client import EmbeddingClient
import llm.embedding_client as ec
print("DEBUG embedding_client file:", ec.__file__)

DB_CONFIG = {
    "dbname": "education_analytics",
    "user": "postgres",
    "password": "postgres",
    "host": "localhost",
    "port": 5432
}

GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
if not GEMINI_API_KEY:
    raise RuntimeError("GEMINI_API_KEY is not set")

embedding_client = ec.EmbeddingClient(api_key=GEMINI_API_KEY, model="gemini-embedding-001")
print("DEBUG embedding model:", embedding_client.model)
print("DEBUG embedding endpoint:", embedding_client.endpoint)

conn = psycopg2.connect(**DB_CONFIG)
cur = conn.cursor()

cur.execute("""
    SELECT trusted_sql_id, embedding_text
    FROM trusted_sql_embeddings
""")
rows = cur.fetchall()

print("Rows found:", len(rows))

for trusted_sql_id, text in rows:
    vec = embedding_client.embed(text)  # Gemini embeddings
    cur.execute("""
        UPDATE trusted_sql_embeddings
        SET embedding = %s
        WHERE trusted_sql_id = %s
    """, (json.dumps(vec), trusted_sql_id))
    print("Updated Gemini embedding for", trusted_sql_id, "len=", len(vec))

conn.commit()
cur.close()
conn.close()
print("Done.")