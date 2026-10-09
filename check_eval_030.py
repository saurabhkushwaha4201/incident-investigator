import json
from services.agent import run_agent

def main():
    with open('data/eval_set.json', 'r') as f:
        eval_data = json.load(f)
        
    query = None
    for item in eval_data:
        if item['id'] == 'eval_030':
            query = item['query']
            break
            
    print(f"Running eval_030: {query}")
    state = run_agent(query)
    print(f"Rewritten: {state.rewritten_query}")
    print(f"Retries: {state.retry_count}")
    print(f"Confidence: {state.confidence}")
    print(f"Candidates:")
    for i, c in enumerate(state.candidates):
        print(f"  {i+1}. {c['incident_id']} - score: {c.get('reranker_score', 'N/A')}")

if __name__ == '__main__':
    main()
