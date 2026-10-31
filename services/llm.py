"""
services/llm.py — Provider-agnostic LLM interface.

Two roles:
  RUNTIME — answers user queries. Uses Groq (free, fast).
  JUDGE   — scores RAGAS evaluation runs (Phase 2+). Uses OpenAI gpt-4o-mini.
             The judge runs infrequently (once per eval run), so the cost
             is a few cents — acceptable for reliable, reproducible scores.
             Small free models (Groq/Llama) produce noisy RAGAS scores that
             don't hold up under scrutiny.

Phase 3 additions (agentic loop):
  rewrite_query()       — rewrites user query into SRE/technical vocabulary.
  generate_structured() — shared JSON-output helper with one parse retry.
  check_confidence()    — scores retrieval quality (HIGH/MEDIUM/LOW).
  check_abstain()       — decides whether to return "insufficient evidence".

Swapping providers is a .env change, not a code change.
"""
import json
import logging
import os
import hashlib
import re
from dataclasses import dataclass
from enum import Enum

from dotenv import load_dotenv

logger = logging.getLogger(__name__)

load_dotenv()

# System prompt: locked in from Phase 1 so Phase 3's agentic loop builds on
# a model that already refuses to guess beyond its context window.
INVESTIGATOR_SYSTEM_PROMPT = """You are an incident investigation assistant for an engineering team.

Rules you must follow:
1. Answer ONLY using the context provided below (retrieved postmortems and/or logs). \
Never use outside knowledge about real companies, real incidents, or general assumptions.
2. Every factual claim you make must cite the incident it came from, using the \
format [incident: <incident_id>].
3. If the provided context does not contain enough information to identify a \
likely root cause, say so explicitly: state "Insufficient evidence" and list what \
additional information (e.g. logs for a specific service/time window, or a related \
postmortem) would help. Do not guess.
4. Be concise. Prefer a short, direct answer with citations over a long narrative.
"""


class Role(str, Enum):
    RUNTIME = "runtime"  # answering user queries — cheap/free model
    JUDGE = "judge"       # RAGAS evaluation only — paid, higher-fidelity model


_ROLE_CONFIG = {
    Role.RUNTIME: {
        "provider": os.getenv("RUNTIME_LLM_PROVIDER", "groq"),
        "model": os.getenv("RUNTIME_LLM_MODEL", "openai/gpt-oss-20b"),
    },
    Role.JUDGE: {
        "provider": os.getenv("JUDGE_LLM_PROVIDER", "openai"),
        "model": os.getenv("JUDGE_LLM_MODEL", "gpt-4o-mini"),
    },
}

_CACHE_FILE = "llm_cache.json"

def _load_cache():
    if os.path.exists(_CACHE_FILE):
        try:
            with open(_CACHE_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logging.warning(f"Failed to load cache: {e}")
    return {}

_CACHE = _load_cache()

def _save_cache():
    try:
        with open(_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(_CACHE, f)
    except Exception as e:
        logging.warning(f"Failed to save cache: {e}")

def _get_cache_key(model: str, system: str | None, prompt: str, temperature: float | None) -> str:
    h = hashlib.sha256()
    h.update(f"{model}|{system}|{prompt}|{temperature}".encode("utf-8"))
    return h.hexdigest()


_CALL_TOKEN_LOG: list[dict] = []

def record_api_call_tokens(model: str, prompt_tokens: int, completion_tokens: int, reasoning_tokens: int = 0, call_type: str = ""):
    _CALL_TOKEN_LOG.append({
        "model": model,
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "reasoning_tokens": reasoning_tokens,
        "total_tokens": prompt_tokens + completion_tokens,
        "call_type": call_type,
    })

def get_call_token_log() -> list[dict]:
    return list(_CALL_TOKEN_LOG)

def clear_call_token_log():
    _CALL_TOKEN_LOG.clear()


def generate(prompt: str, role: Role = Role.RUNTIME, system: str | None = None, temperature: float | None = None) -> str:
    """
    Single entry point for all LLM calls in the project.
    Dispatches to the configured provider for the given role.
    """
    config = _ROLE_CONFIG[role]
    provider = config["provider"]
    model = config["model"]

    cache_disabled = os.getenv("LLM_CACHE_DISABLED", "0") == "1"
    cache_key = _get_cache_key(model, system, prompt, temperature)
    if not cache_disabled and cache_key in _CACHE:
        cached_val = _CACHE[cache_key]
        if isinstance(cached_val, dict) and "text" in cached_val:
            tok = cached_val.get("token_info")
            if tok:
                record_api_call_tokens(
                    model=tok.get("model", model),
                    prompt_tokens=tok.get("prompt_tokens", 0),
                    completion_tokens=tok.get("completion_tokens", 0),
                    reasoning_tokens=tok.get("reasoning_tokens", 0),
                    call_type="cache_hit",
                )
            else:
                record_api_call_tokens(model=model, prompt_tokens=0, completion_tokens=0, reasoning_tokens=0, call_type="cache_hit")
            return cached_val["text"]
        else:
            record_api_call_tokens(model=model, prompt_tokens=0, completion_tokens=0, reasoning_tokens=0, call_type="cache_hit")
            return cached_val

    if provider == "groq":
        res = _call_groq(prompt, model, system, temperature)
    elif provider == "gemini":
        res = _call_gemini(prompt, model, system, temperature)
    elif provider == "openai":
        res = _call_openai(prompt, model, system, temperature)
    else:
        raise ValueError(f"Unknown LLM provider: '{provider}'. Expected: groq | gemini | openai")

    last_tokens = _CALL_TOKEN_LOG[-1] if _CALL_TOKEN_LOG else None
    _CACHE[cache_key] = {
        "text": res,
        "token_info": dict(last_tokens) if last_tokens else None,
    }
    if not cache_disabled:
        _save_cache()
    return res


def build_query_prompt(user_query: str, retrieved_chunks: list[dict]) -> str:
    """
    Build the user-turn prompt for a /query call.
    retrieved_chunks: list of {"incident_id": str, "chunk_text": str}
    """
    context_block = "\n\n".join(
        f"[incident: {c['incident_id']}]\n{c['chunk_text']}" for c in retrieved_chunks
    )
    return f"""Context (retrieved postmortem excerpts):
{context_block}

User's incident description:
{user_query}

Respond following the rules in your system prompt."""


# ---------------------------------------------------------------------------
# Phase 3 — Agentic loop LLM helpers
# ---------------------------------------------------------------------------

# Prompts are defined as module-level constants so standalone tests can
# import and inspect them without calling the LLM.

_REWRITE_SYSTEM = (
    "You are an SRE query specialist. Your only job is to rewrite a natural-language "
    "incident description into precise technical search terms that will surface relevant "
    "postmortems. Use infrastructure terminology: service names, failure modes, error "
    "patterns, protocol terms. Output ONLY the rewritten query on a single line. "
    "Do NOT use Boolean operators (AND, OR) or quote marks. Write natural space-separated terms. "
    "No explanation, no preamble, no bullet points."
)

_REWRITE_RETRY_SYSTEM = (
    "You are an SRE query specialist. Your only job is to rewrite an incident description "
    "from a DIFFERENT angle than the previous attempt, to surface postmortems that may use "
    "different vocabulary. Focus on the mechanism or consequence rather than the symptom, "
    "or vice versa. Output ONLY the rewritten query on a single line. "
    "Do NOT use Boolean operators (AND, OR) or quote marks. Write natural space-separated terms. "
    "No explanation, no preamble, no bullet points."
)

_CONFIDENCE_SYSTEM = (
    "You are a retrieval quality judge for an incident investigation system. "
    "You will be shown a query and the top-3 retrieved postmortem chunk summaries, "
    "each labeled with its section type (e.g. Root Cause, Timeline, Resolution).\n\n"
    "Your job: judge whether the retrieval found chunks whose FAILURE MECHANISM is "
    "consistent with what the query describes.\n"
    "Respond with valid JSON only — no markdown, no explanation outside the JSON.\n"
    'Schema: {"confidence": "HIGH"|"MEDIUM"|"LOW", "reasoning": "<one sentence>", "should_retry": true|false}\n\n'
    "Rules:\n"
    "- HIGH: At least 2 chunks are from the same failure domain AND the failure mechanism "
    "is consistent with the query symptoms (e.g., if the query says latency only, chunks "
    "about error-generating failures like thread pool exhaustion producing 503s are a "
    "mechanism mismatch even if they are in the right service domain).\n"
    "- MEDIUM: 1 chunk is plausibly relevant, OR the domain matches but mechanism fit is "
    "uncertain. Use for genuinely ambiguous cases — not as a way to avoid LOW.\n"
    "- LOW: ALL chunks fail both domain AND mechanism match. Fire LOW when the query "
    "explicitly says 'no errors' / 'not failing' but retrieved chunks ONLY describe "
    "failure modes that generate client-visible errors (4xx/5xx). Also LOW when ALL "
    "chunks are from completely unrelated failure domains.\n"
    "- should_retry: true if confidence is LOW or MEDIUM.\n"
    "- Do NOT write a user-facing response. Your output feeds a routing decision.\n\n"
    "EXAMPLES:\n"
    "Example 1 (HIGH - Do not retry):\n"
    "Query: Search cluster is returning empty results but no errors\n"
    "Chunk [Root Cause]: The indexing service lost sync with the main database after a schema migration, causing the search index to be silently empty without throwing errors.\n"
    'Response: {"confidence": "HIGH", "reasoning": "The query describes a silent failure (empty results, no errors), matching the chunk\'s mechanism of silently losing sync without throwing errors.", "should_retry": false}\n\n'
    "Example 2 (LOW - Retry needed):\n"
    "Query: Search cluster is rejecting all queries with 503 Service Unavailable\n"
    "Chunk [Root Cause]: The indexing service lost sync with the main database after a schema migration, causing the search index to be silently empty without throwing errors.\n"
    'Response: {"confidence": "LOW", "reasoning": "Superficial domain match (search cluster), but mechanism mismatch. The query specifies active rejection with 503 errors, while the chunk describes a silent failure without errors.", "should_retry": true}'
)

_ABSTAIN_SYSTEM = (
    "You are a final evidence judge for an incident investigation system. "
    "The retrieval pipeline has been exhausted. You will be shown the query and the "
    "summaries of the best chunks found after all retry attempts. "
    "Your job: decide whether there is genuinely insufficient evidence to answer. "
    "Respond with valid JSON only — no markdown, no explanation outside the JSON.\n"
    'Schema: {"abstain": true|false, "reasoning": "<one sentence>"}\n'
    "Rules:\n"
    "- abstain=true only if NONE of the chunks are plausibly about the same failure domain.\n"
    "- abstain=false if at least one chunk could support a partial answer with a caveat.\n"
    "- Do NOT write a user-facing response. Your output feeds a routing decision."
)


@dataclass
class ConfidenceResult:
    confidence: str   # "HIGH" | "MEDIUM" | "LOW"
    reasoning: str
    should_retry: bool


@dataclass
class AbstainResult:
    abstain: bool
    reasoning: str


_LAST_REWRITE_RAW: str | None = None
_LAST_FALLBACK_USED: bool = False

def get_last_rewrite_meta() -> tuple[str | None, bool]:
    """Return (raw_rewrite_before_fallback, fallback_used) for the last rewrite_query call."""
    return _LAST_REWRITE_RAW, _LAST_FALLBACK_USED

def rewrite_query(query: str, previous_rewrite: str | None = None) -> str:
    """
    Rewrite a natural-language incident description into SRE/technical vocabulary.

    Decision 4 (phase3_build_decisions.md): single string field — tight prompt +
    .strip() is the right amount of engineering. No JSON schema enforcement needed.

    Args:
        query:            The original user query.
        previous_rewrite: If set, this is a retry rewrite — use _REWRITE_RETRY_SYSTEM
                          which explicitly asks for a different angle.

    Returns:
        Rewritten query string, stripped. Never empty — falls back to original query
        if the LLM returns an empty string.
    """
    global _LAST_REWRITE_RAW, _LAST_FALLBACK_USED
    system = _REWRITE_RETRY_SYSTEM if previous_rewrite else _REWRITE_SYSTEM

    if previous_rewrite:
        prompt = (
            f"Original incident description:\n{query}\n\n"
            f"Previous rewrite (DO NOT repeat this angle):\n{previous_rewrite}\n\n"
            "Rewrite from a different angle:"
        )
    else:
        prompt = f"Incident description to rewrite:\n{query}"

    raw = generate(prompt, role=Role.RUNTIME, system=system, temperature=0.0).strip()
    raw = re.sub(r"^\s*(rewrite|rewritten query)\s*:\s*", "", raw, flags=re.I).strip()
    _LAST_REWRITE_RAW = raw
    _LAST_FALLBACK_USED = False
    result = raw
    
    # check similarity
    query_tokens = set(query.lower().split())
    result_tokens = set(result.lower().split())
    if query_tokens and len(query_tokens.intersection(result_tokens)) / len(query_tokens.union(result_tokens)) > 0.7:
        re_prompt = prompt + "\n\nYour previous rewrite was too similar to the original. Introduce DIFFERENT terminology (e.g. specific infrastructure or failure mechanisms)."
        result2 = generate(re_prompt, role=Role.RUNTIME, system=system, temperature=0.2).strip()
        result2 = re.sub(r"^\s*(rewrite|rewritten query)\s*:\s*", "", result2, flags=re.I).strip()
        if result2:
            result = result2

    if not result:
        logger.warning("rewrite_query returned empty string — falling back to original query")
        _LAST_FALLBACK_USED = True
        return query
    return result



def generate_structured(
    prompt: str,
    system: str,
    role: Role = Role.RUNTIME,
) -> dict:
    """
    Request JSON output from the LLM, parse it, retry once on parse failure.

    Decision 4 (phase3_build_decisions.md): used for multi-field structured outputs
    (confidence check, abstain decision) where a bare string response is too fragile.

    Uses Groq's json_object response_format when provider is Groq. Falls back to
    plain generate() + json.loads() for other providers.
    
    Sets temperature=0.0 to ensure deterministic behavior for routing decisions.

    Raises:
        ValueError: if two consecutive parse attempts both fail (model is broken).
    """
    config = _ROLE_CONFIG[role]
    provider = config["provider"]
    model = config["model"]

    cache_disabled = os.getenv("LLM_CACHE_DISABLED", "0") == "1"
    cache_key = _get_cache_key(model, system, prompt, 0.0)
    if not cache_disabled and cache_key in _CACHE:
        cached_val = _CACHE[cache_key]
        if isinstance(cached_val, dict) and "structured_data" in cached_val:
            tok = cached_val.get("token_info")
            if tok:
                record_api_call_tokens(
                    model=tok.get("model", model),
                    prompt_tokens=tok.get("prompt_tokens", 0),
                    completion_tokens=tok.get("completion_tokens", 0),
                    reasoning_tokens=tok.get("reasoning_tokens", 0),
                    call_type="cache_hit",
                )
            else:
                record_api_call_tokens(model=model, prompt_tokens=0, completion_tokens=0, reasoning_tokens=0, call_type="cache_hit")
            return cached_val["structured_data"]
        else:
            record_api_call_tokens(model=model, prompt_tokens=0, completion_tokens=0, reasoning_tokens=0, call_type="cache_hit")
            return cached_val

    for attempt in range(2):
        if provider == "groq":
            raw = _call_groq_json(prompt, model, system, temperature=0.0)
        else:
            raw = generate(prompt, role=role, system=system, temperature=0.0)

        try:
            # Clean up markdown formatting which Gemini often includes
            clean_raw = raw.strip()
            if clean_raw.startswith("```json"):
                clean_raw = clean_raw[7:]
            elif clean_raw.startswith("```"):
                clean_raw = clean_raw[3:]
            if clean_raw.endswith("```"):
                clean_raw = clean_raw[:-3]
            clean_raw = clean_raw.strip()
            parsed = json.loads(clean_raw)
            last_tokens = _CALL_TOKEN_LOG[-1] if _CALL_TOKEN_LOG else None
            _CACHE[cache_key] = {
                "structured_data": parsed,
                "token_info": dict(last_tokens) if last_tokens else None,
            }
            if not cache_disabled:
                _save_cache()
            return parsed
        except json.JSONDecodeError as exc:
            logger.warning(
                "generate_structured: JSON parse failed (attempt %d/2): %s | raw=%r",
                attempt + 1, exc, raw[:200],
            )

    raise ValueError(
        f"generate_structured: failed to parse valid JSON after 2 attempts. "
        f"Last raw response: {raw!r:.200}"
    )


def check_confidence(query: str, top3_chunks: list[dict]) -> ConfidenceResult:
    """
    Score the quality of a retrieval result for the query.

    Args:
        query:       The (possibly rewritten) query.
        top3_chunks: Top-3 candidate dicts, each containing at least:
                       - chunk_summary (str): short summary for the chunk
                       - section_type (str|None): e.g. 'root_cause', 'timeline'
                     Uses summaries (not full chunk_text) per Decision 2.
                     section_type is included in the prompt to give domain signal
                     when summary text is generic (e.g. a Timeline chunk whose
                     first sentence is a timestamp rather than a failure description).

    Returns:
        ConfidenceResult with confidence (HIGH/MEDIUM/LOW), reasoning, should_retry.
    """
    def _fmt(i: int, c: dict) -> str:
        stype = (c.get("section_type") or "unknown").replace("_", " ").title()
        summary = c.get("chunk_summary") or c.get("chunk_text", "")[:150]
        return f"  Chunk {i+1} [{stype}]: {summary}"

    summaries_block = "\n".join(_fmt(i, c) for i, c in enumerate(top3_chunks))
    prompt = (
        f"Query: {query}\n\n"
        f"Top-3 retrieved chunk summaries:\n{summaries_block}\n\n"
        "Is the retrieval from the right failure domain for this query?"
    )
    data = generate_structured(prompt, system=_CONFIDENCE_SYSTEM)

    confidence = str(data.get("confidence", "MEDIUM")).upper()
    if confidence not in ("HIGH", "MEDIUM", "LOW"):
        logger.warning("check_confidence: unexpected confidence value %r — defaulting to MEDIUM", confidence)
        confidence = "MEDIUM"

    return ConfidenceResult(
        confidence=confidence,
        reasoning=str(data.get("reasoning", "")),
        should_retry=bool(data.get("should_retry", confidence == "LOW")),
    )



def check_abstain(query: str, best_summaries: list[str]) -> AbstainResult:
    """
    After retry budget is exhausted, decide whether to abstain.

    Kept separate from check_confidence() per Decision 2.4 in phase3_plan.md:
    conflating retry-decision and abstain-decision risks abstaining on attempt 1
    before a second query angle was tried.

    Args:
        query:          The original user query.
        best_summaries: chunk_summary strings of the best candidates found
                        across all retrieval attempts.

    Returns:
        AbstainResult with abstain (bool) and reasoning.
    """
    summaries_block = "\n".join(
        f"  Chunk {i+1}: {s}" for i, s in enumerate(best_summaries)
    )
    prompt = (
        f"Query: {query}\n\n"
        f"Best retrieved chunk summaries (after all retries):\n{summaries_block}\n\n"
        "Should the system abstain from answering?"
    )
    data = generate_structured(prompt, system=_ABSTAIN_SYSTEM)

    return AbstainResult(
        abstain=bool(data.get("abstain", False)),
        reasoning=str(data.get("reasoning", "")),
    )


# ---------------------------------------------------------------------------
# Provider implementations — imported lazily so unused providers don't need
# their SDK installed.
# ---------------------------------------------------------------------------

_GROQ_RATE_LIMIT_ENABLED = os.getenv("GROQ_RATE_LIMIT", "0") == "1"


def _groq_call_with_retry(client, messages: list[dict], model: str, extra_kwargs: dict) -> str:
    """
    Inner helper: calls Groq and handles 429 Retry-After gracefully.
    If GROQ_RATE_LIMIT=1, also paces calls using the module-level limiter.
    Always retries up to 5 times on rate-limit errors.
    """
    import time
    from groq import RateLimitError
    from services.rate_limiter import groq_limiter

    estimated_tokens = sum(len(m["content"]) // 3 for m in messages)

    for attempt in range(5):
        if _GROQ_RATE_LIMIT_ENABLED:
            groq_limiter.wait_if_needed(estimated_tokens)

        try:
            resp = client.chat.completions.create(model=model, messages=messages, **extra_kwargs)
            actual = resp.usage.total_tokens if resp.usage else estimated_tokens
            if resp.usage:
                details = getattr(resp.usage, "completion_tokens_details", None)
                reasoning = getattr(details, "reasoning_tokens", 0) if details else 0
                record_api_call_tokens(
                    model=getattr(resp, "model", model),
                    prompt_tokens=resp.usage.prompt_tokens,
                    completion_tokens=resp.usage.completion_tokens,
                    reasoning_tokens=reasoning,
                )
            if _GROQ_RATE_LIMIT_ENABLED:
                groq_limiter.record(actual)
            return resp.choices[0].message.content
        except RateLimitError as exc:
            # Honour the Retry-After header if present; fall back to exponential backoff.
            retry_after = None
            if hasattr(exc, "response") and exc.response is not None:
                retry_after = exc.response.headers.get("retry-after")
            wait_s = float(retry_after) if retry_after else min(4 ** attempt, 60)
            logger.warning(
                "Groq 429 on attempt %d/%d — waiting %.1fs (retry-after=%s)",
                attempt + 1, 5, wait_s, retry_after,
            )
            time.sleep(wait_s)

    raise RuntimeError("Groq call failed after 5 rate-limit retries")


def _call_groq(prompt: str, model: str, system: str | None, temperature: float | None = None) -> str:
    from groq import Groq
    client = Groq(api_key=os.environ["GROQ_API_KEY"])
    messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}
    ]
    extra = {}
    if temperature is not None:
        extra["temperature"] = temperature
    return _groq_call_with_retry(client, messages, model, extra)


def _call_groq_json(prompt: str, model: str, system: str | None, temperature: float | None = None) -> str:
    """
    Like _call_groq() but uses response_format={"type": "json_object"} to
    instruct Groq to always return valid JSON. Used by generate_structured().

    Note: Groq's json_object mode requires the system prompt to explicitly
    mention JSON (which all _*_SYSTEM constants already do). If the system
    prompt does not mention JSON, Groq may return a non-JSON response even in
    this mode — the parse-retry in generate_structured() handles that case.
    """
    from groq import Groq
    client = Groq(api_key=os.environ["GROQ_API_KEY"])
    messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}
    ]
    extra = {"response_format": {"type": "json_object"}}
    if temperature is not None:
        extra["temperature"] = temperature
    return _groq_call_with_retry(client, messages, model, extra)


def _call_gemini(prompt: str, model: str, system: str | None, temperature: float | None = None) -> str:
    import time
    from google import genai
    from google.genai import errors

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    config = {}
    if system:
        config["system_instruction"] = system
    if temperature is not None:
        config["temperature"] = temperature

    for attempt in range(5):
        try:
            resp = client.models.generate_content(
                model=model,
                contents=prompt,
                config=config,
            )
            return resp.text
        except errors.ServerError as e:
            if attempt == 4:
                raise
            logger.warning("Gemini 503 on attempt %d/5 — waiting 10s", attempt + 1)
            time.sleep(10.0)
        except errors.ClientError as e:
            if attempt == 4:
                raise
            # Check if it's a 429 quota error (5 RPM limit)
            if "429" in str(e) or "RESOURCE_EXHAUSTED" in str(e):
                logger.warning("Gemini 429 RPM limit on attempt %d/5 — waiting 20s", attempt + 1)
                time.sleep(20.0)
            else:
                raise



def _call_openai(prompt: str, model: str, system: str | None, temperature: float | None = None) -> str:
    from openai import OpenAI
    client = OpenAI(api_key=os.environ["OPENAI_API_KEY"])
    messages = ([{"role": "system", "content": system}] if system else []) + [
        {"role": "user", "content": prompt}
    ]
    extra = {}
    if temperature is not None:
        extra["temperature"] = temperature
    resp = client.chat.completions.create(model=model, messages=messages, **extra)
    return resp.choices[0].message.content
