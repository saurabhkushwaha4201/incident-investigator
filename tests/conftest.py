import os

# Set offline mode for Hugging Face to avoid hanging on network calls in local sandboxes
if not os.getenv("CI"):
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.environ.setdefault("TRANSFORMERS_OFFLINE", "1")
