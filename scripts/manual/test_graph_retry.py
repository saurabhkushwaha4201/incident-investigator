import sys, os
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..')))
from services.agent import run_agent

print("Running dummy query to test retry_count...")
state = run_agent("Request latency spiked massively for billing and gateway but no errors are being returned")
print("Final retry_count:", state.retry_count)
print("Abstained:", state.abstained)
assert state.retry_count <= 2, f"retry_count was {state.retry_count}, expected <= 2"
print("Assertion passed!")
