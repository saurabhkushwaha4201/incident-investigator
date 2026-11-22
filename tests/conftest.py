import os

# Set offline mode for Hugging Face to avoid hanging on network calls in Windows sandbox
os.environ["HF_HUB_OFFLINE"] = "1"
os.environ["TRANSFORMERS_OFFLINE"] = "1"
