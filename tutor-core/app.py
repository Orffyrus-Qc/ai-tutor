"""
AI Tutor core: personal memory + curriculum hooks + sandbox + internet tools.
Called by n8n (and can be tested directly).
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timezone
from typing import Any
from urllib.parse import quote_plus

import httpx
import psycopg
from fastapi import FastAPI, HTTPException
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

app = FastAPI(title="AI Tutor Core", version="1.0.0")

DB_DSN = (
    f"host={os.getenv('TUTOR_DB_HOST', 'postgres')} "
    f"port={os.getenv('TUTOR_DB_PORT', '5432')} "
    f"dbname={os.getenv('TUTOR_DB_NAME', 'tutor')} "
    f"user={os.getenv('TUTOR_DB_USER', 'tutor')} "
    f"password={os.getenv('TUTOR_DB_PASSWORD', 'tutor_change_me_please')}"
)

SANDBOX_URL = os.getenv("SANDBOX_URL", "http://sandbox:8080").rstrip("/")
QDRANT_URL = os.getenv("QDRANT_URL", "http://qdrant:6333").rstrip("/")
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "").strip()
DEEPSEEK_API_KEY = os.getenv("DEEPSEEK_API_KEY", "").strip()
XAI_API_KEY = os.getenv("XAI_API_KEY", "").strip()
OLLAMA_BASE_URL = os.getenv("OLLAMA_BASE_URL", "http://host.docker.internal:11434").rstrip("/")
OLLAMA_MODEL = os.getenv("OLLAMA_MODEL", "qwen2.5:14b")
DEFAULT_MODEL_PROVIDER = os.getenv("LLM_PROVIDER", "auto")  # auto|ollama|gemini|deepseek|xai
MAX_HISTORY = int(os.getenv("MAX_HISTORY", "16"))


class ChatRequest(BaseModel):
    user_id: str
    username: str | None = None
    message: str = Field(..., min_length=1, max_length=12000)
    platform: str = "discord"
    channel_id: str | None = None
    session_id: str | None = None


class ChatResponse(BaseModel):
    reply: str
    learner_id: str
    provider: str
    tools_used: list[str] = []


def db() -> psycopg.Connection:
    return psycopg.connect(DB_DSN, row_factory=dict_row)


def ensure_learner(user_id: str, username: str | None) -> dict[str, Any]:
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO learners (discord_user_id, display_name)
                VALUES (%s, %s)
                ON CONFLICT (discord_user_id) DO UPDATE
                  SET display_name = COALESCE(EXCLUDED.display_name, learners.display_name),
                      updated_at = NOW()
                RETURNING *
                """,
                (user_id, username),
            )
            learner = cur.fetchone()
            assert learner is not None
            cur.execute(
                """
                INSERT INTO learner_profile (learner_id)
                VALUES (%s)
                ON CONFLICT (learner_id) DO NOTHING
                """,
                (learner["id"],),
            )
            conn.commit()
            return learner


def get_profile(learner_id: str) -> dict[str, Any]:
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM learner_profile WHERE learner_id = %s",
                (learner_id,),
            )
            row = cur.fetchone()
            return row or {}


def get_facts(learner_id: str, limit: int = 20) -> list[dict[str, Any]]:
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT fact, category FROM personal_facts
                WHERE learner_id = %s AND active
                ORDER BY updated_at DESC
                LIMIT %s
                """,
                (learner_id, limit),
            )
            return list(cur.fetchall())


def get_history(learner_id: str, limit: int = MAX_HISTORY) -> list[dict[str, Any]]:
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT role, content FROM chat_messages
                WHERE learner_id = %s
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (learner_id, limit),
            )
            rows = list(cur.fetchall())
            rows.reverse()
            return rows


def save_message(learner_id: str, role: str, content: str, session_id: str | None, meta: dict | None = None) -> None:
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO chat_messages (learner_id, session_id, role, content, meta)
                VALUES (%s, %s, %s, %s, %s::jsonb)
                """,
                (learner_id, session_id, role, content, json.dumps(meta or {})),
            )
            conn.commit()


def save_facts(learner_id: str, facts: list[dict[str, str]]) -> None:
    if not facts:
        return
    with db() as conn:
        with conn.cursor() as cur:
            for f in facts:
                fact = (f.get("fact") or "").strip()
                if not fact:
                    continue
                cur.execute(
                    """
                    INSERT INTO personal_facts (learner_id, fact, category, source)
                    VALUES (%s, %s, %s, 'chat')
                    """,
                    (learner_id, fact, f.get("category") or "general"),
                )
            conn.commit()


def update_profile_topics(learner_id: str, weak: list[str], mastered: list[str]) -> None:
    if not weak and not mastered:
        return
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT weak_topics, mastered_topics FROM learner_profile WHERE learner_id = %s", (learner_id,))
            row = cur.fetchone() or {"weak_topics": [], "mastered_topics": []}
            weak_set = list(dict.fromkeys((row.get("weak_topics") or []) + weak))
            mastered_set = list(dict.fromkeys((row.get("mastered_topics") or []) + mastered))
            cur.execute(
                """
                UPDATE learner_profile
                SET weak_topics = %s, mastered_topics = %s, updated_at = NOW()
                WHERE learner_id = %s
                """,
                (weak_set, mastered_set, learner_id),
            )
            conn.commit()


def log_learning(learner_id: str, topic: str, event_type: str, detail: str | None = None) -> None:
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO learning_log (learner_id, topic, event_type, detail)
                VALUES (%s, %s, %s, %s)
                """,
                (learner_id, topic, event_type, detail),
            )
            conn.commit()


async def run_sandbox(language: str, code: str) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=60.0) as client:
        r = await client.post(
            f"{SANDBOX_URL}/execute",
            json={"language": language, "code": code},
        )
        r.raise_for_status()
        return r.json()


async def web_search(query: str, max_results: int = 5) -> list[dict[str, str]]:
    """DuckDuckGo HTML-lite search (no API key). Internet enabled for the tutor."""
    url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
    headers = {"User-Agent": "AITutor/1.0 (education; +local)"}
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        r = await client.get(url, headers=headers)
        r.raise_for_status()
        html = r.text

    # crude extraction of result links/titles
    results: list[dict[str, str]] = []
    for m in re.finditer(
        r'uddg=([^&"]+).*?class="result__a"[^>]*>(.*?)</a>',
        html,
        flags=re.I | re.S,
    ):
        link = httpx.URL(m.group(1)).path  # may be encoded
        try:
            from urllib.parse import unquote

            link = unquote(m.group(1))
        except Exception:  # noqa: BLE001
            link = m.group(1)
        title = re.sub(r"<.*?>", "", m.group(2)).strip()
        if title and link.startswith("http"):
            results.append({"title": title, "url": link})
        if len(results) >= max_results:
            break

    if not results:
        # fallback: return search URL so model can cite
        results = [{"title": f"Search: {query}", "url": f"https://duckduckgo.com/?q={quote_plus(query)}"}]
    return results


async def fetch_url(url: str, max_chars: int = 8000) -> str:
    headers = {"User-Agent": "AITutor/1.0 (education; +local)"}
    async with httpx.AsyncClient(timeout=20.0, follow_redirects=True) as client:
        r = await client.get(url, headers=headers)
        r.raise_for_status()
        text = r.text
    text = re.sub(r"(?is)<script.*?>.*?</script>", " ", text)
    text = re.sub(r"(?is)<style.*?>.*?</style>", " ", text)
    text = re.sub(r"(?is)<[^>]+>", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_chars]


def pick_provider() -> str:
    if DEFAULT_MODEL_PROVIDER != "auto":
        return DEFAULT_MODEL_PROVIDER
    # Prefer free local Ollama when present, then cloud keys
    if OLLAMA_BASE_URL:
        return "ollama"
    if GEMINI_API_KEY:
        return "gemini"
    if DEEPSEEK_API_KEY:
        return "deepseek"
    if XAI_API_KEY:
        return "xai"
    return "none"


async def call_llm(provider: str, system: str, messages: list[dict[str, str]]) -> str:
    if provider == "ollama":
        return await call_ollama(system, messages)
    if provider == "gemini":
        return await call_gemini(system, messages)
    if provider == "deepseek":
        return await call_openai_compatible(
            base_url="https://api.deepseek.com/v1",
            api_key=DEEPSEEK_API_KEY,
            model="deepseek-chat",
            system=system,
            messages=messages,
        )
    if provider == "xai":
        return await call_openai_compatible(
            base_url="https://api.x.ai/v1",
            api_key=XAI_API_KEY,
            model="grok-4.5",
            system=system,
            messages=messages,
        )
    raise HTTPException(
        status_code=503,
        detail="No LLM configured. Start Ollama or set GEMINI_API_KEY / DEEPSEEK_API_KEY / XAI_API_KEY in W:\\ai-tutor\\.env",
    )


async def call_ollama(system: str, messages: list[dict[str, str]]) -> str:
    payload = {
        "model": OLLAMA_MODEL,
        "stream": False,
        "messages": [{"role": "system", "content": system}] + messages,
        "options": {"temperature": 0.4},
    }
    async with httpx.AsyncClient(timeout=180.0) as client:
        r = await client.post(f"{OLLAMA_BASE_URL}/api/chat", json=payload)
        if r.status_code >= 400:
            raise HTTPException(status_code=502, detail=f"Ollama error: {r.text[:500]}")
        data = r.json()
    try:
        return data["message"]["content"]
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"Bad Ollama response: {data}") from exc


async def call_gemini(system: str, messages: list[dict[str, str]]) -> str:
    # Gemini generateContent
    model = os.getenv("GEMINI_MODEL", "gemini-2.0-flash")
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={GEMINI_API_KEY}"
    contents = []
    for m in messages:
        role = "user" if m["role"] == "user" else "model"
        contents.append({"role": role, "parts": [{"text": m["content"]}]})
    body = {
        "system_instruction": {"parts": [{"text": system}]},
        "contents": contents,
        "generationConfig": {"temperature": 0.4},
    }
    async with httpx.AsyncClient(timeout=90.0) as client:
        r = await client.post(url, json=body)
        if r.status_code >= 400:
            raise HTTPException(status_code=502, detail=f"Gemini error: {r.text[:500]}")
        data = r.json()
    try:
        return data["candidates"][0]["content"]["parts"][0]["text"]
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=502, detail=f"Bad Gemini response: {data}") from exc


async def call_openai_compatible(
    base_url: str,
    api_key: str,
    model: str,
    system: str,
    messages: list[dict[str, str]],
) -> str:
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": system}] + messages,
        "temperature": 0.4,
    }
    headers = {"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=90.0) as client:
        r = await client.post(f"{base_url}/chat/completions", headers=headers, json=payload)
        if r.status_code >= 400:
            raise HTTPException(status_code=502, detail=f"LLM error: {r.text[:500]}")
        data = r.json()
    return data["choices"][0]["message"]["content"]


TOOL_INSTRUCTION = """
You are a patient personal tutor with long-term memory and tools.

When you need tools, output ONLY a JSON object (no markdown) in this form:
{"tool":"web_search","query":"..."}
{"tool":"fetch_url","url":"https://..."}
{"tool":"run_code","language":"python","code":"..."}
{"tool":"remember","facts":[{"fact":"...","category":"preference|level|goal|other"}],"weak_topics":["..."],"mastered_topics":["..."],"topic":"...","event_type":"practiced|struggled|mastered|asked"}
{"tool":"final","reply":"your full answer to the student"}

Rules:
- Prefer teaching step-by-step; check understanding; keep Discord-friendly length when possible.
- Use run_code to demonstrate or verify programming answers (sandbox has internet).
- Use web_search / fetch_url for current facts or documentation (you have internet).
- Use remember when you learn something durable about the student.
- End with tool final.
"""


def build_system(profile: dict[str, Any], facts: list[dict[str, Any]]) -> str:
    fact_lines = "\n".join(f"- ({f.get('category')}) {f.get('fact')}" for f in facts) or "- (none yet)"
    return f"""{TOOL_INSTRUCTION}

Student profile:
- level: {profile.get('level')}
- preferences: {json.dumps(profile.get('preferences') or {})}
- weak_topics: {profile.get('weak_topics')}
- mastered_topics: {profile.get('mastered_topics')}
- notes: {profile.get('notes')}

Known personal facts:
{fact_lines}

UTC now: {datetime.now(timezone.utc).isoformat()}
"""


def parse_tool_json(text: str) -> dict[str, Any] | None:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    # find first JSON object
    start = text.find("{")
    end = text.rfind("}")
    if start < 0 or end < 0:
        return None
    chunk = text[start : end + 1]
    try:
        return json.loads(chunk)
    except json.JSONDecodeError:
        return None


@app.get("/health")
async def health() -> dict[str, Any]:
    db_ok = False
    try:
        with db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                db_ok = True
    except Exception as exc:  # noqa: BLE001
        return {"status": "degraded", "db": False, "error": str(exc), "provider": pick_provider()}
    return {"status": "ok", "db": db_ok, "provider": pick_provider(), "sandbox": SANDBOX_URL}


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest) -> ChatResponse:
    learner = ensure_learner(req.user_id, req.username)
    learner_id = str(learner["id"])
    session_id = req.session_id or req.channel_id or "default"

    profile = get_profile(learner_id)
    facts = get_facts(learner_id)
    history = get_history(learner_id)

    save_message(learner_id, "user", req.message, session_id, {"platform": req.platform})

    provider = pick_provider()
    system = build_system(profile, facts)
    messages: list[dict[str, str]] = [{"role": h["role"], "content": h["content"]} for h in history]
    messages.append({"role": "user", "content": req.message})

    tools_used: list[str] = []
    final_reply: str | None = None

    # tool loop (bounded)
    for _ in range(6):
        raw = await call_llm(provider, system, messages)
        tool = parse_tool_json(raw)
        if not tool or "tool" not in tool:
            final_reply = raw
            break

        name = tool.get("tool")
        tools_used.append(str(name))

        if name == "final":
            final_reply = str(tool.get("reply") or "").strip() or raw
            break

        if name == "web_search":
            query = str(tool.get("query") or req.message)
            results = await web_search(query)
            observation = json.dumps({"web_search": results}, ensure_ascii=False)
        elif name == "fetch_url":
            url = str(tool.get("url") or "")
            if not url.startswith("http"):
                observation = json.dumps({"error": "invalid url"})
            else:
                try:
                    body = await fetch_url(url)
                    observation = json.dumps({"url": url, "text": body}, ensure_ascii=False)
                except Exception as exc:  # noqa: BLE001
                    observation = json.dumps({"error": str(exc)})
        elif name == "run_code":
            language = str(tool.get("language") or "python")
            code = str(tool.get("code") or "")
            try:
                result = await run_sandbox(language, code)
                observation = json.dumps({"sandbox": result}, ensure_ascii=False)
            except Exception as exc:  # noqa: BLE001
                observation = json.dumps({"error": str(exc)})
        elif name == "remember":
            save_facts(learner_id, tool.get("facts") or [])
            update_profile_topics(
                learner_id,
                list(tool.get("weak_topics") or []),
                list(tool.get("mastered_topics") or []),
            )
            topic = str(tool.get("topic") or "general")
            event_type = str(tool.get("event_type") or "asked")
            log_learning(learner_id, topic, event_type, tool.get("detail"))
            observation = json.dumps({"remembered": True})
        else:
            observation = json.dumps({"error": f"unknown tool {name}"})

        messages.append({"role": "assistant", "content": raw})
        messages.append({"role": "user", "content": f"TOOL_RESULT: {observation}\nContinue. Use final when ready."})

    if not final_reply:
        final_reply = "I couldn't finish that reasoning loop. Please try again."

    save_message(
        learner_id,
        "assistant",
        final_reply,
        session_id,
        {"provider": provider, "tools_used": tools_used},
    )

    return ChatResponse(
        reply=final_reply,
        learner_id=learner_id,
        provider=provider,
        tools_used=tools_used,
    )
