import os
import requests


class GeminiSQLError(Exception):
    pass


class GeminiSQLGenerator:
    """
    Calls Gemini API to generate SQL from a prompt.
    """

    def __init__(self, api_key: str):
        if not api_key:
            raise ValueError("Gemini API key is required")

        self.api_key = api_key
        self.endpoint = (
            "https://generativelanguage.googleapis.com/v1beta/"
            "models/gemini-1.5-pro:generateContent"
        )

    def generate_sql(self, prompt: str) -> str:
        payload = {
            "contents": [
                {
                    "parts": [
                        {"text": prompt}
                    ]
                }
            ]
        }

        headers = {
            "Content-Type": "application/json"
        }

        response = requests.post(
            f"{self.endpoint}?key={self.api_key}",
            headers=headers,
            json=payload,
            timeout=30
        )

        if response.status_code != 200:
            raise GeminiSQLError(
                f"Gemini API error {response.status_code}: {response.text}"
            )

        data = response.json()

        try:
            sql_text = (
                data["candidates"][0]
                ["content"]["parts"][0]["text"]
                .strip()
            )
        except (KeyError, IndexError) as e:
            raise GeminiSQLError(
                f"Invalid Gemini response format: {data}"
            ) from e

        return sql_text

