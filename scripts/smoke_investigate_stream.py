"""
scripts/smoke_investigate_stream.py — Smoke test the SSE investigate stream endpoint.
Query: eval_001 ("Users are reporting they were charged twice for the same order in the last hour")
"""
import sys
import os

# Set offline for Hugging Face to avoid hanging on network calls
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
os.environ["LLM_CACHE_DISABLED"] = "1"

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from fastapi.testclient import TestClient
from main import app

def run_smoke():
    query_text = "Users are reporting they were charged twice for the same order in the last hour"
    print(f"Executing smoke stream on query: '{query_text}'\n")
    print("-" * 80)

    with TestClient(app) as client:
        with client.stream("POST", "/api/investigate/stream", json={"query": query_text}) as response:
            assert response.status_code == 200, f"Expected 200, got {response.status_code}"
            assert "text/event-stream" in response.headers["content-type"], f"Expected text/event-stream, got {response.headers['content-type']}"

            for line in response.iter_lines():
                if line:
                    print(line)

    print("-" * 80)
    print("Smoke test stream finished successfully.")

if __name__ == "__main__":
    run_smoke()
