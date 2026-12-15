import os
import requests
from typing import Any, Dict, List


class EmbeddingClientError(Exception):
    pass


class EmbeddingClient:
    """
    Gemini embedding client.

    Uses the Gemini embedding endpoint to embed user questions
    and trusted example texts for similarity search.

    NOTE:
    - This call has its own quotas, separate from generateContent.
    """

    def __init__(self, api_key: str, model: str = "gemini-embedding-001") -> None:
        if not api_key:
            raise ValueError("GEMINI_API_KEY is required for EmbeddingClient")

        self.api_key = api_key
        self.model = model
        self.endpoint = (
            f"https://generativelanguage.googleapis.com/v1beta/"
            f"models/{self.model}:embedContent"
        )

    def embed(self, text: str) -> List[float]:
        text = text.strip()
        if not text:
            raise EmbeddingClientError("Cannot embed empty text")

        payload: Dict[str, Any] = {
            "content": {
                "parts": [{"text": text}]
            }
        }

        response = requests.post(
            f"{self.endpoint}?key={self.api_key}",
            json=payload,
            timeout=30
        )

        if response.status_code != 200:
            raise EmbeddingClientError(
                f"Embedding API error {response.status_code}: {response.text}"
            )

        data = response.json()

        try:
            return data["embedding"]["values"]
        except KeyError as exc:
            raise EmbeddingClientError(f"Unexpected embedding response: {data}") from exc
