import json
demoted = ['eval_004', 'eval_019', 'eval_023', 'eval_024', 'eval_025']
with open('phase3_eval_results.jsonl', 'r') as f:
    for line in f:
        if not line.strip(): continue
        d = json.loads(line)
        if d['eval_id'] in demoted:
            print(f"{d['eval_id']}: retries={d['retry_count']}, conf={d['confidence']}")
