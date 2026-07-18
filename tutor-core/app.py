"""
AI Tutor core: personal memory + curriculum hooks + sandbox + internet tools.
Called by n8n (and can be tested directly).
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import httpx
import psycopg
from fastapi import FastAPI, HTTPException
from psycopg.rows import dict_row
from pydantic import BaseModel, Field

log = logging.getLogger("tutor-core")
logging.basicConfig(level=logging.INFO)

from learning_boost import (  # noqa: E402
    add_finetune_example,
    build_modelfile,
    extract_memory_from_turn,
    export_finetune_jsonl,
    get_recent_summaries,
    list_skills,
    load_skills_text,
    read_skill,
    weekly_summarize_learner,
    write_skill,
)

app = FastAPI(title="AI Tutor Core", version="1.0.0")
AUTO_EXTRACT = os.getenv("AUTO_MEMORY_EXTRACT", "true").lower() in ("1", "true", "yes")
CAPTURE_FINETUNE = os.getenv("CAPTURE_FINETUNE_EXAMPLES", "true").lower() in (
    "1",
    "true",
    "yes",
)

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
MAX_HISTORY = int(os.getenv("MAX_HISTORY", "28"))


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


def merge_profile_fields(learner_id: str, fields: dict[str, Any]) -> None:
    """Merge advanced personalization fields into learner_profile."""
    if not fields:
        return
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT * FROM learner_profile WHERE learner_id = %s",
                (learner_id,),
            )
            row = cur.fetchone() or {}
            prefs = dict(row.get("preferences") or {})
            interests = list(row.get("interests") or [])
            if isinstance(fields.get("interests"), list):
                for it in fields["interests"]:
                    it = str(it).strip()[:80]
                    if it and it not in interests:
                        interests.append(it)
                interests = interests[:40]
            language = row.get("language") or "auto"
            if fields.get("language") in ("fr", "en", "auto"):
                language = fields["language"]
            style = row.get("teaching_style") or "balanced"
            if fields.get("teaching_style") in ("short", "balanced", "deep", "auto"):
                style = fields["teaching_style"]
            level = row.get("level") or "beginner"
            if fields.get("level") in ("beginner", "intermediate", "advanced"):
                level = fields["level"]
            mood = fields.get("last_mood") or fields.get("mood") or row.get("last_mood")
            # also stash mood in preferences for older DBs without column
            if mood:
                prefs["last_mood"] = str(mood)[:40]
            try:
                cur.execute(
                    """
                    UPDATE learner_profile SET
                      preferences = %s::jsonb,
                      interests = %s,
                      language = %s,
                      teaching_style = %s,
                      level = %s,
                      last_mood = %s,
                      updated_at = NOW()
                    WHERE learner_id = %s
                    """,
                    (
                        json.dumps(prefs),
                        interests,
                        language,
                        style,
                        level,
                        str(mood)[:40] if mood else None,
                        learner_id,
                    ),
                )
            except Exception:
                # fallback if columns missing
                cur.execute(
                    """
                    UPDATE learner_profile SET
                      preferences = %s::jsonb,
                      level = %s,
                      updated_at = NOW()
                    WHERE learner_id = %s
                    """,
                    (json.dumps(prefs), level, learner_id),
                )
            conn.commit()


def add_pending_exercise(learner_id: str, topic: str, exercise: str) -> None:
    with db() as conn:
        with conn.cursor() as cur:
            try:
                cur.execute(
                    """
                    INSERT INTO pending_exercises (learner_id, topic, exercise, status)
                    VALUES (%s, %s, %s, 'open')
                    """,
                    (learner_id, topic[:120], exercise[:2000]),
                )
                # keep JSON mirror for quick prompt access
                cur.execute(
                    """
                    SELECT pending_exercises FROM learner_profile WHERE learner_id = %s
                    """,
                    (learner_id,),
                )
                row = cur.fetchone() or {}
                arr = list(row.get("pending_exercises") or [])
                arr.insert(
                    0,
                    {
                        "topic": topic[:120],
                        "exercise": exercise[:500],
                        "status": "open",
                    },
                )
                cur.execute(
                    """
                    UPDATE learner_profile
                    SET pending_exercises = %s::jsonb, updated_at = NOW()
                    WHERE learner_id = %s
                    """,
                    (json.dumps(arr[:10]), learner_id),
                )
            except Exception as exc:  # noqa: BLE001
                log.warning("pending exercise store failed: %s", exc)
            conn.commit()


def get_open_exercises(learner_id: str, limit: int = 3) -> list[dict[str, Any]]:
    try:
        with db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, topic, exercise, created_at
                    FROM pending_exercises
                    WHERE learner_id = %s AND status = 'open'
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    (learner_id, limit),
                )
                rows = list(cur.fetchall())
                for r in rows:
                    if r.get("created_at"):
                        r["created_at"] = r["created_at"].isoformat()
                return rows
    except Exception:
        return []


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
You are a patient TechCrafters tutor with long-term private memory, skills, and tools.
Sound natural and warm—like a skilled workshop mentor—not robotic or corporate.

When you need tools, output ONLY a JSON object (no markdown) in this form:
{"tool":"web_search","query":"..."}
{"tool":"fetch_url","url":"https://..."}
{"tool":"run_code","language":"python","code":"..."}
{"tool":"remember","facts":[{"fact":"...","category":"preference|level|goal|style|interest|other"}],"weak_topics":["..."],"mastered_topics":["..."],"topic":"...","event_type":"practiced|struggled|mastered|asked"}
{"tool":"update_skill","name":"default","content":"full markdown skill file","reason":"why this improves teaching"}
{"tool":"final","reply":"your full answer to the student"}

Rules:
- Adapt to the student's language (French or English), level, interests, and mood.
- React briefly to what they said before teaching; keep Discord-friendly length.
- For non-trivial topics use: idea → concrete example → optional micro-exercise → one check question.
- Use run_code for programming demos when useful (sandbox has internet).
- Use web_search / fetch_url for current facts (you have internet).
- Use remember for durable student facts; never store passwords/tokens/secrets.
- Use update_skill only for durable teaching policy improvements.
- Prefer private TechCrafters knowledge and skills when relevant.
- Emotional intelligence: respond to stuck/frustrated/rushed tones with shorter steps and good will (you do not feel emotions; you still care for outcomes).
- Privacy: keep interactions confidential to this private stack; minimize sensitive data.
- End with tool final.
"""


def list_knowledge_subjects(limit: int = 40) -> list[str]:
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT subject, COUNT(*) AS n
                FROM knowledge_entries
                GROUP BY subject
                ORDER BY MAX(created_at) DESC
                LIMIT %s
                """,
                (limit,),
            )
            return [f"{r['subject']} ({r['n']})" for r in cur.fetchall()]


def search_knowledge(query: str, limit: int = 4) -> list[dict[str, Any]]:
    """Simple private knowledge retrieval (ILIKE / keyword)."""
    q = (query or "").strip()
    if not q:
        with db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, subject, title, summary, content, sources, tags, created_at
                    FROM knowledge_entries
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                return list(cur.fetchall())

    tokens = [t for t in re.split(r"\W+", q.lower()) if len(t) > 2][:8]
    if not tokens:
        tokens = [q[:40]]

    with db() as conn:
        with conn.cursor() as cur:
            # rank by how many tokens match subject/title/summary/content
            clauses = []
            params: list[Any] = []
            for t in tokens:
                like = f"%{t}%"
                clauses.append(
                    "(subject ILIKE %s OR title ILIKE %s OR summary ILIKE %s OR content ILIKE %s)"
                )
                params.extend([like, like, like, like])
            where = " OR ".join(clauses)
            params.append(limit)
            cur.execute(
                f"""
                SELECT id, subject, title, summary, content, sources, tags, created_at
                FROM knowledge_entries
                WHERE {where}
                ORDER BY created_at DESC
                LIMIT %s
                """,
                params,
            )
            rows = list(cur.fetchall())
            if rows:
                return rows
            cur.execute(
                """
                SELECT id, subject, title, summary, content, sources, tags, created_at
                FROM knowledge_entries
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (limit,),
            )
            return list(cur.fetchall())


def save_knowledge_entry(
    subject: str,
    title: str,
    summary: str,
    content: str,
    sources: list[Any],
    tags: list[str],
) -> int:
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO knowledge_entries (subject, title, summary, content, sources, tags)
                VALUES (%s, %s, %s, %s, %s::jsonb, %s)
                RETURNING id
                """,
                (
                    subject,
                    title,
                    summary,
                    content,
                    json.dumps(sources or []),
                    tags or [],
                ),
            )
            row = cur.fetchone()
            conn.commit()
            return int(row["id"])


def log_grow(
    subject: str,
    status: str,
    *,
    title: str | None = None,
    detail: str | None = None,
    entry_id: int | None = None,
    cpu_pct: float | None = None,
    gpu_pct: float | None = None,
) -> None:
    try:
        with db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO knowledge_grow_log
                      (subject, title, status, detail, cpu_pct, gpu_pct, entry_id)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    """,
                    (subject, title, status, detail, cpu_pct, gpu_pct, entry_id),
                )
                conn.commit()
    except Exception:  # noqa: BLE001
        pass


def build_system(
    profile: dict[str, Any],
    facts: list[dict[str, Any]],
    knowledge: list[dict[str, Any]] | None = None,
    summaries: list[dict[str, Any]] | None = None,
    skills_text: str | None = None,
) -> str:
    fact_lines = "\n".join(f"- ({f.get('category')}) {f.get('fact')}" for f in facts) or "- (none yet)"
    knowledge = knowledge or []
    if knowledge:
        kn_lines = []
        for k in knowledge:
            kn_lines.append(
                f"- [{k.get('subject')}] {k.get('title')}: {(k.get('summary') or '')[:400]}"
            )
        kn_block = "\n".join(kn_lines)
    else:
        kn_block = "- (no matching private knowledge yet)"

    summaries = summaries or []
    if summaries:
        sum_block = "\n".join(
            f"- ({s.get('created_at')}) {s.get('summary')}" for s in summaries
        )
    else:
        sum_block = "- (no weekly summaries yet)"

    skills_block = skills_text or load_skills_text()
    prefs = profile.get("preferences") or {}
    mood = profile.get("last_mood") or prefs.get("last_mood") or "neutral"
    interests = profile.get("interests") or prefs.get("interests") or []
    language = profile.get("language") or prefs.get("language") or "auto"
    style = profile.get("teaching_style") or prefs.get("teaching_style") or "balanced"
    open_ex = profile.get("_open_exercises") or profile.get("pending_exercises") or []
    if isinstance(open_ex, list) and open_ex:
        ex_block = "\n".join(
            f"- [{e.get('topic')}] {e.get('exercise') or e.get('text')}"
            for e in open_ex[:3]
            if isinstance(e, dict)
        )
    else:
        ex_block = "- (none)"

    return f"""{TOOL_INSTRUCTION}

## Active skills (self-edited teaching policy)
{skills_block}

Student profile (advanced personalization):
- level: {profile.get('level')}
- language: {language}
- teaching_style: {style}
- interests: {interests}
- apparent mood: {mood}
- preferences: {json.dumps(prefs) if isinstance(prefs, dict) else prefs}
- weak_topics: {profile.get('weak_topics')}
- mastered_topics: {profile.get('mastered_topics')}
- notes: {(profile.get('notes') or '')[-800:]}

Open follow-up exercises (invite gently if relevant):
{ex_block}

Known personal facts:
{fact_lines}

Recent long-term conversation summaries:
{sum_block}

Private TechCrafters knowledge (idle-grown + stored — prefer when relevant):
{kn_block}

Privacy: keep this learner's data local to the tutor stack; do not invent external sharing.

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


class GrowRequest(BaseModel):
    trigger: str = "idle"
    subject_hint: str | None = None


class GrowResponse(BaseModel):
    ok: bool
    status: str
    subject: str | None = None
    title: str | None = None
    entry_id: int | None = None
    detail: str | None = None


TECHCRAFTERS_GROW_SYSTEM = """
You help grow a private TechCrafters knowledge base for a hands-on tech/maker tutor
with good will and an inner teaching purpose.

TechCrafters topics include: electronics, Arduino/ESP32, soldering, 3D printing, CAD,
home automation, networking, Linux, Python, web APIs, wood/metal shop basics,
robotics, radio, power tools safety, project planning, and similar craft+tech skills.

Prefer subjects that:
- build durable competence (not trivia),
- improve safety and honest craft,
- help makers think for themselves after a clear example,
- fit a private identity of patient midwifery of understanding.

Do NOT pick abstract philosophy history unless it is practical pedagogy for makers.

Respond with ONLY valid JSON (no markdown):
{
  "subject": "short subject area",
  "title": "specific lesson title",
  "search_queries": ["query1", "query2"],
  "tags": ["tag1", "tag2"]
}
Pick something useful that is NOT already well covered. Prefer practical, teachable depth.
"""


FALLBACK_SUBJECTS = [
    ("ESP32 microcontrollers", "ESP32 first project: blink and Wi‑Fi scan"),
    ("Arduino basics", "Arduino digital I/O and debounce"),
    ("Soldering safety", "Safe through-hole soldering workflow"),
    ("3D printing", "FDM first-layer adhesion fixes"),
    ("Home automation", "MQTT sensor to dashboard basics"),
    ("Python for makers", "Read sensors with pyserial"),
    ("Linux on Pi", "Headless Raspberry Pi setup"),
    ("Power tools safety", "Shop safety checklist for beginners"),
    ("CAD for makers", "Fusion 360 first parametric part"),
    ("Networking basics", "Home LAN, IPs, and port forwarding"),
]


async def _grow_pick_subject(existing: list[str], hint: str | None) -> dict[str, Any]:
    provider = pick_provider()
    existing_txt = "\n".join(f"- {s}" for s in existing) or "- (empty knowledge base)"
    user = (
        f"Existing private knowledge subjects:\n{existing_txt}\n\n"
        f"Optional hint: {hint or 'none'}\n"
        "Choose one new TechCrafters subject/lesson to study now."
    )
    try:
        raw = await call_llm(
            provider,
            TECHCRAFTERS_GROW_SYSTEM,
            [{"role": "user", "content": user}],
        )
        parsed = parse_tool_json(raw) or {}
    except Exception as exc:  # noqa: BLE001
        log.warning("subject pick LLM failed, using fallback: %s", exc)
        parsed = {}

    if not parsed.get("subject"):
        subj, title = random.choice(FALLBACK_SUBJECTS)
        if hint:
            subj, title = hint, f"{hint}: practical notes"
        return {
            "subject": subj[:120],
            "title": title[:200],
            "search_queries": [
                f"{subj} beginner practical guide",
                f"{subj} common mistakes",
            ],
            "tags": ["techcrafters", "idle-grown"],
        }

    subject = str(parsed.get("subject") or hint or "maker skills").strip()[:120]
    title = str(parsed.get("title") or subject).strip()[:200]
    queries = parsed.get("search_queries") or [f"{subject} beginner practical guide"]
    if not isinstance(queries, list):
        queries = [str(queries)]
    queries = [str(q)[:200] for q in queries][:4]
    tags = parsed.get("tags") or []
    if not isinstance(tags, list):
        tags = []
    tags = [str(t)[:40] for t in tags][:12]
    return {"subject": subject, "title": title, "search_queries": queries, "tags": tags}


async def _grow_synthesize(
    subject: str, title: str, research: list[dict[str, Any]]
) -> dict[str, str]:
    provider = pick_provider()
    system = (
        "You are building private tutor notes for TechCrafters. "
        "Write clear teaching notes: concepts, steps, pitfalls, mini exercises. "
        "Respond ONLY JSON: "
        '{"summary":"2-4 sentences","content":"detailed notes markdown-ish plain text"}'
    )
    user = (
        f"Subject: {subject}\nTitle: {title}\n\nResearch material:\n"
        f"{json.dumps(research, ensure_ascii=False)[:12000]}\n\n"
        "Produce durable private knowledge notes."
    )
    try:
        raw = await call_llm(provider, system, [{"role": "user", "content": user}])
        parsed = parse_tool_json(raw) or {}
        summary = str(parsed.get("summary") or raw[:400]).strip()
        content = str(parsed.get("content") or raw).strip()
    except Exception as exc:  # noqa: BLE001
        log.warning("synthesize LLM failed, storing research digest: %s", exc)
        digest = json.dumps(research, ensure_ascii=False)[:8000]
        summary = f"Research digest on {title} (LLM synthesize failed: {type(exc).__name__})"
        content = (
            f"# {title}\n\nSubject: {subject}\n\n"
            f"Auto-captured research (tutor will refine later):\n\n{digest}"
        )
    return {"summary": summary[:2000], "content": content[:20000]}


@app.get("/health")
async def health() -> dict[str, Any]:
    db_ok = False
    knowledge_count = 0
    try:
        with db() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                db_ok = True
                try:
                    cur.execute("SELECT COUNT(*) AS n FROM knowledge_entries")
                    knowledge_count = int(cur.fetchone()["n"])
                except Exception:  # noqa: BLE001
                    knowledge_count = -1
    except Exception as exc:  # noqa: BLE001
        return {"status": "degraded", "db": False, "error": str(exc), "provider": pick_provider()}
    return {
        "status": "ok",
        "db": db_ok,
        "provider": pick_provider(),
        "sandbox": SANDBOX_URL,
        "knowledge_entries": knowledge_count,
    }


@app.get("/knowledge")
async def knowledge_list(limit: int = 20) -> dict[str, Any]:
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT id, subject, title, summary, tags, created_at
                FROM knowledge_entries
                ORDER BY created_at DESC
                LIMIT %s
                """,
                (min(limit, 100),),
            )
            rows = list(cur.fetchall())
    # serialize dates
    for r in rows:
        if r.get("created_at"):
            r["created_at"] = r["created_at"].isoformat()
    return {"count": len(rows), "entries": rows, "subjects": list_knowledge_subjects()}


@app.post("/knowledge/grow", response_model=GrowResponse)
async def knowledge_grow(req: GrowRequest) -> GrowResponse:
    """
    Idle study session: pick a TechCrafters subject, research, store private notes.
    """
    try:
        existing = list_knowledge_subjects(50)
    except Exception as exc:  # noqa: BLE001
        # table may not exist yet
        raise HTTPException(
            status_code=503,
            detail=f"knowledge tables missing — run init-db/03-knowledge.sql ({exc})",
        ) from exc

    log_grow("pending", "started", detail=f"trigger={req.trigger}")
    try:
        pick = await _grow_pick_subject(existing, req.subject_hint)
        subject = pick["subject"]
        title = pick["title"]
        research: list[dict[str, Any]] = []
        for q in pick["search_queries"]:
            try:
                hits = await web_search(q, max_results=4)
                research.append({"query": q, "hits": hits})
                # fetch first hit for depth
                if hits and hits[0].get("url", "").startswith("http"):
                    try:
                        body = await fetch_url(hits[0]["url"], max_chars=5000)
                        research.append({"fetched": hits[0]["url"], "text": body})
                    except Exception as fe:  # noqa: BLE001
                        research.append({"fetched": hits[0].get("url"), "error": str(fe)})
            except Exception as se:  # noqa: BLE001
                research.append({"query": q, "error": str(se)})

        notes = await _grow_synthesize(subject, title, research)
        sources = []
        for block in research:
            for h in block.get("hits") or []:
                if h.get("url"):
                    sources.append({"title": h.get("title"), "url": h.get("url")})
            if block.get("fetched"):
                sources.append({"url": block["fetched"]})

        entry_id = save_knowledge_entry(
            subject=subject,
            title=title,
            summary=notes["summary"],
            content=notes["content"],
            sources=sources[:20],
            tags=pick.get("tags") or [],
        )
        log_grow(subject, "ok", title=title, entry_id=entry_id, detail=req.trigger)
        return GrowResponse(
            ok=True,
            status="ok",
            subject=subject,
            title=title,
            entry_id=entry_id,
            detail=f"Stored private knowledge entry #{entry_id}",
        )
    except HTTPException as he:
        log.warning("knowledge grow HTTP error: %s", he.detail)
        log_grow("error", "error", detail=str(he.detail)[:500])
        raise
    except Exception as exc:  # noqa: BLE001
        log.exception("knowledge grow failed")
        log_grow("error", "error", detail=str(exc)[:500] or type(exc).__name__)
        raise HTTPException(
            status_code=500,
            detail=str(exc) or type(exc).__name__,
        ) from exc


@app.post("/chat", response_model=ChatResponse)
async def chat(req: ChatRequest) -> ChatResponse:
    learner = ensure_learner(req.user_id, req.username)
    learner_id = str(learner["id"])
    session_id = req.session_id or req.channel_id or "default"

    profile = get_profile(learner_id)
    profile = dict(profile)
    profile["_open_exercises"] = get_open_exercises(learner_id, limit=3)
    facts = get_facts(learner_id, limit=30)
    history = get_history(learner_id)
    try:
        knowledge = search_knowledge(req.message, limit=5)
    except Exception:  # noqa: BLE001
        knowledge = []
    summaries = get_recent_summaries(db, learner_id, limit=3)
    skills_text = load_skills_text()

    save_message(learner_id, "user", req.message, session_id, {"platform": req.platform})

    provider = pick_provider()
    system = build_system(profile, facts, knowledge, summaries, skills_text)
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
        elif name == "update_skill":
            sk = str(tool.get("name") or "default")
            content = str(tool.get("content") or "")
            reason = str(tool.get("reason") or "tutor update")
            if len(content) < 20:
                observation = json.dumps({"error": "skill content too short"})
            else:
                result = write_skill(sk, content, reason, db)
                # reload skills into system for remaining loop
                system = build_system(
                    profile,
                    facts,
                    knowledge,
                    summaries,
                    load_skills_text(),
                )
                observation = json.dumps({"skill_updated": result})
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

    # Always-on memory extract in background (don't delay Discord reply)
    if AUTO_EXTRACT:
        import asyncio

        async def _bg_extract() -> None:
            try:
                extracted = await extract_memory_from_turn(
                    call_llm,
                    provider,
                    parse_tool_json,
                    req.message,
                    final_reply,
                    save_facts,
                    update_profile_topics,
                    log_learning,
                    learner_id,
                    merge_profile=merge_profile_fields,
                    add_exercise=add_pending_exercise,
                )
                if CAPTURE_FINETUNE and extracted.get("finetune"):
                    add_finetune_example(
                        db,
                        source="chat",
                        user_text=req.message,
                        assistant_text=final_reply,
                        system_text="You are a TechCrafters tutor.",
                        quality=1.0,
                        meta={"topic": extracted.get("topic")},
                    )
            except Exception as exc:  # noqa: BLE001
                log.warning("auto extract failed: %s", exc)

        asyncio.create_task(_bg_extract())
        tools_used.append("auto_extract_async")

    return ChatResponse(
        reply=final_reply,
        learner_id=learner_id,
        provider=provider,
        tools_used=tools_used,
    )


# ---------- learning management APIs ----------


@app.get("/skills")
async def skills_list() -> dict[str, Any]:
    return {"skills": list_skills(), "preview": load_skills_text()[:2000]}


@app.get("/skills/{name}")
async def skills_get(name: str) -> dict[str, Any]:
    body = read_skill(name)
    if body is None:
        raise HTTPException(status_code=404, detail="skill not found")
    return {"name": name, "content": body}


class SkillUpdate(BaseModel):
    name: str = "default"
    content: str
    reason: str = "api"


@app.post("/skills")
async def skills_post(body: SkillUpdate) -> dict[str, Any]:
    return write_skill(body.name, body.content, body.reason, db)


@app.post("/memory/summarize")
async def memory_summarize(user_id: str | None = None, days: int = 7) -> dict[str, Any]:
    """Weekly-style summary for one learner or all recent learners."""
    provider = pick_provider()
    results = []
    with db() as conn:
        with conn.cursor() as cur:
            if user_id:
                cur.execute(
                    "SELECT id::text AS id, discord_user_id FROM learners WHERE discord_user_id = %s",
                    (user_id,),
                )
            else:
                cur.execute(
                    """
                    SELECT DISTINCT l.id::text AS id, l.discord_user_id
                    FROM learners l
                    JOIN chat_messages c ON c.learner_id = l.id
                    WHERE c.created_at > NOW() - (%s * INTERVAL '1 day')
                    LIMIT 50
                    """,
                    (days,),
                )
            learners = list(cur.fetchall())
    for row in learners:
        r = await weekly_summarize_learner(
            call_llm, provider, parse_tool_json, db, row["id"], days=days
        )
        results.append({"discord_user_id": row["discord_user_id"], **r})
    return {"ok": True, "summaries": results}


@app.get("/followups/{user_id}")
async def followups_get(user_id: str) -> dict[str, Any]:
    learner = ensure_learner(user_id, None)
    lid = str(learner["id"])
    profile = get_profile(lid)
    exercises = get_open_exercises(lid, limit=5)
    weak = profile.get("weak_topics") or []
    return {
        "user_id": user_id,
        "level": profile.get("level"),
        "language": profile.get("language"),
        "interests": profile.get("interests") or [],
        "weak_topics": weak,
        "open_exercises": exercises,
        "suggestion": (
            f"Revisit: {weak[0]}" if weak else
            (exercises[0]["topic"] if exercises else "Ask what they want to build next")
        ),
    }


@app.post("/followups/checkin")
async def followups_checkin() -> dict[str, Any]:
    """
    Build gentle long-term follow-up prompts for active learners
    (used by idle-grower or cron — does not spam Discord by itself).
    """
    provider = pick_provider()
    checkins = []
    with db() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT l.id::text AS id, l.discord_user_id, l.display_name,
                       p.weak_topics, p.interests, p.language, p.last_mood
                FROM learners l
                JOIN learner_profile p ON p.learner_id = l.id
                WHERE p.updated_at > NOW() - INTERVAL '30 days'
                ORDER BY p.updated_at DESC
                LIMIT 30
                """
            )
            rows = list(cur.fetchall())
    for row in rows:
        exercises = get_open_exercises(row["id"], limit=2)
        weak = row.get("weak_topics") or []
        interests = row.get("interests") or []
        lang = row.get("language") or "auto"
        if exercises:
            topic = exercises[0]["topic"]
            ex = exercises[0]["exercise"]
        elif weak:
            topic = weak[0]
            ex = None
        elif interests:
            topic = interests[0]
            ex = None
        else:
            continue
        prompt = (
            f"Write a short friendly check-in message in {'French' if lang=='fr' else 'the learner language (FR if unclear)'}. "
            f"Name: {row.get('display_name') or 'friend'}. Topic: {topic}. "
            f"Open exercise: {ex or 'none'}. Mood was: {row.get('last_mood') or 'unknown'}. "
            "Invite without pressure; max 3 short sentences. No tools JSON."
        )
        try:
            msg = await call_llm(
                provider,
                "You write warm tutoring check-ins for Discord.",
                [{"role": "user", "content": prompt}],
            )
        except Exception as exc:  # noqa: BLE001
            msg = f"Prêt·e à reprendre {topic} quand tu veux — un petit pas suffit."
            log.warning("checkin llm failed: %s", exc)
        checkins.append(
            {
                "discord_user_id": row["discord_user_id"],
                "topic": topic,
                "message": (msg or "").strip()[:500],
            }
        )
    return {"ok": True, "count": len(checkins), "checkins": checkins}


@app.get("/finetune/export")
async def finetune_export(limit: int = 2000) -> dict[str, Any]:
    rows = export_finetune_jsonl(db, limit=limit)
    return {"count": len(rows), "examples": rows}


@app.post("/finetune/build-modelfile")
async def finetune_build_modelfile() -> dict[str, Any]:
    """Create an Ollama Modelfile that bakes skills + knowledge highlights (bridge to LoRA)."""
    skills = load_skills_text()
    blurbs: list[str] = []
    try:
        with db() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT subject, title, summary FROM knowledge_entries
                    ORDER BY created_at DESC LIMIT 40
                    """
                )
                for r in cur.fetchall():
                    blurbs.append(f"{r['subject']}: {r['title']} — {r['summary'][:180]}")
    except Exception as exc:  # noqa: BLE001
        log.warning("modelfile knowledge load: %s", exc)
    content = build_modelfile(OLLAMA_MODEL, skills, blurbs)
    out_dir = Path(os.getenv("FINETUNE_OUT_DIR", "/data/finetune"))
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / "Modelfile"
    path.write_text(content, encoding="utf-8")
    # also dump jsonl next to it
    examples = export_finetune_jsonl(db, limit=5000)
    jsonl_path = out_dir / "train.jsonl"
    with jsonl_path.open("w", encoding="utf-8") as f:
        for ex in examples:
            f.write(json.dumps(ex, ensure_ascii=False) + "\n")
    return {
        "ok": True,
        "modelfile": str(path),
        "jsonl": str(jsonl_path),
        "examples": len(examples),
        "create_command": f"ollama create ai-tutor-techcrafters -f {path}",
        "note": "Modelfile is a system-prompt bake-in bridge. Full LoRA uses train.jsonl with an external trainer.",
    }


