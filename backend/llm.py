"""Answer generation. Real LLM call when OPENAI_API_KEY is set; otherwise an
honest extractive fallback that says no LLM was used."""
import logging
from typing import List, Dict, Any, Tuple

from backend.config import settings

logger = logging.getLogger("nexusrag.llm")

SYSTEM_PROMPT = (
    "You answer questions using ONLY the numbered context passages provided. "
    "Cite passages inline like [1] or [2]. If the context does not contain the "
    "answer, say you could not find it in the documents. Do not use outside knowledge."
)

_client = None
_usage = {"day": "", "total": 0, "users": {}}


def _within_budget(user_id: str) -> bool:
    """Count one LLM call against per-user and global daily caps (in-memory, resets daily/restart)."""
    import datetime
    day = datetime.datetime.utcnow().strftime("%Y-%m-%d")
    if _usage["day"] != day:
        _usage.update({"day": day, "total": 0, "users": {}})
    if _usage["total"] >= settings.LLM_DAILY_LIMIT_GLOBAL or \
            _usage["users"].get(user_id, 0) >= settings.LLM_DAILY_LIMIT_PER_USER:
        return False
    _usage["total"] += 1
    _usage["users"][user_id] = _usage["users"].get(user_id, 0) + 1
    return True


def _get_client():
    global _client
    if _client is None and settings.OPENAI_API_KEY:
        from openai import OpenAI
        _client = OpenAI(api_key=settings.OPENAI_API_KEY)
    return _client


def build_context(chunks: List[Dict[str, Any]]) -> str:
    return "\n\n".join(
        f"[{i}] Source: {c['payload']['name']}\n{c['payload']['content']}"
        for i, c in enumerate(chunks, 1)
    )


def generate_answer(query: str, chunks: List[Dict[str, Any]], user_id: str = "anon") -> Tuple[str, str, int]:
    """Returns (answer_text, mode, tokens_used). mode is 'llm' or 'extractive'."""
    if not chunks:
        return ("I searched the knowledge base but could not find anything relevant to your question.",
                "none", 0)
    client = _get_client()
    if client is not None and _within_budget(user_id):
        try:
            resp = client.chat.completions.create(
                model=settings.LLM_MODEL,
                max_tokens=settings.LLM_MAX_TOKENS,
                temperature=0.1,
                messages=[
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": f"Context:\n{build_context(chunks)}\n\nQuestion: {query}"},
                ],
            )
            text = (resp.choices[0].message.content or "").strip()
            used = getattr(getattr(resp, "usage", None), "total_tokens", 0) or 0
            return text, "llm", used
        except Exception:
            logger.exception("LLM call failed; using extractive fallback")
    if client is None:
        why = "AI-written answers are turned off in this deployment's configuration"
    else:
        why = "the usage limit was reached or the model call failed"
    lines = [f"No AI-written answer was generated ({why}), so these are the most relevant excerpts from your documents:"]
    for i, c in enumerate(chunks[:3], 1):
        lines.append(f"[{i}] {c['payload']['name']}: {c['payload']['content'][:300].strip()}")
    return "\n\n".join(lines), "extractive", 0
