"""
Learning improvements:
1) Stronger memory — extract after chat, conversation summaries
2) Fine-tune corpus export + high-quality example capture
3) Self-editing skill files with revision history
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Awaitable

from psycopg.rows import dict_row

log = logging.getLogger("tutor-core.learning")

SKILLS_DIR = Path(os.getenv("SKILLS_DIR", "/skills"))
MAX_SKILL_CHARS = int(os.getenv("MAX_SKILL_CHARS", "12000"))


# ---------- skills (self-edit) ----------

def ensure_skills_dir() -> None:
    SKILLS_DIR.mkdir(parents=True, exist_ok=True)
    default = SKILLS_DIR / "default.md"
    if not default.exists():
        default.write_text(
            "# AI Tutor default skill\n\nBe a patient TechCrafters tutor.\n",
            encoding="utf-8",
        )


def list_skills() -> list[str]:
    ensure_skills_dir()
    return sorted(p.stem for p in SKILLS_DIR.glob("*.md"))


def load_skills_text(max_chars: int = MAX_SKILL_CHARS) -> str:
    ensure_skills_dir()
    parts: list[str] = []
    total = 0
    # default first, then others
    files = sorted(SKILLS_DIR.glob("*.md"), key=lambda p: (p.stem != "default", p.stem))
    for p in files:
        try:
            body = p.read_text(encoding="utf-8").strip()
        except Exception:
            continue
        chunk = f"### skill:{p.stem}\n{body}\n"
        if total + len(chunk) > max_chars:
            break
        parts.append(chunk)
        total += len(chunk)
    return "\n".join(parts) if parts else "(no skills loaded)"


def read_skill(name: str) -> str | None:
    ensure_skills_dir()
    safe = re.sub(r"[^a-zA-Z0-9_-]", "", name)[:64]
    path = SKILLS_DIR / f"{safe}.md"
    if not path.exists():
        return None
    return path.read_text(encoding="utf-8")


def write_skill(
    name: str,
    content: str,
    reason: str,
    db_connect: Callable,
) -> dict[str, Any]:
    ensure_skills_dir()
    safe = re.sub(r"[^a-zA-Z0-9_-]", "", name)[:64] or "default"
    path = SKILLS_DIR / f"{safe}.md"
    text = (content or "").strip()
    if len(text) > 20000:
        text = text[:20000]
    # keep previous for history
    prev = path.read_text(encoding="utf-8") if path.exists() else ""
    path.write_text(text + "\n", encoding="utf-8")
    try:
        with db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO skill_revisions (skill_name, content, reason)
                    VALUES (%s, %s, %s)
                    """,
                    (safe, prev or text, reason[:500] if reason else "update"),
                )
                conn.commit()
    except Exception as exc:  # noqa: BLE001
        log.warning("skill revision log failed: %s", exc)
    return {"skill": safe, "path": str(path), "bytes": len(text)}


# ---------- memory extract / summaries ----------

async def extract_memory_from_turn(
    call_llm: Callable[..., Awaitable[str]],
    provider: str,
    parse_json: Callable[[str], dict | None],
    user_message: str,
    assistant_reply: str,
    save_facts: Callable,
    update_topics: Callable,
    log_learning: Callable,
    learner_id: str,
    merge_profile: Callable | None = None,
    add_exercise: Callable | None = None,
) -> dict[str, Any]:
    """Always-on extraction so learning does not depend on the model calling remember."""
    system = (
        "Extract durable student memory + light personalization from this tutoring turn. "
        "Respect privacy: never store passwords, tokens, addresses, phone numbers, or full real names if avoidable. "
        "Return ONLY JSON:\n"
        "{"
        '"facts":[{"fact":"...","category":"preference|level|goal|style|interest|other"}],'
        '"weak_topics":["..."],'
        '"mastered_topics":["..."],'
        '"interests":["..."],'
        '"language":"fr|en|auto",'
        '"teaching_style":"short|balanced|deep|auto",'
        '"level":"beginner|intermediate|advanced|",'
        '"mood":"curious|stuck|frustrated|excited|rushed|calm|anxious|neutral",'
        '"exercise":{"topic":"...","text":"..."} or null,'
        '"topic":"main topic or empty",'
        '"event_type":"practiced|struggled|mastered|asked|none",'
        '"finetune":true/false'
        "}\n"
        "Only high-confidence durable items. exercise only if a real micro-practice was proposed. "
        "finetune=true if this is a great teaching Q&A pair."
    )
    user = f"Student:\n{user_message}\n\nTutor:\n{assistant_reply[:3000]}"
    try:
        raw = await call_llm(provider, system, [{"role": "user", "content": user}])
        data = parse_json(raw) or {}
    except Exception as exc:  # noqa: BLE001
        log.warning("memory extract failed: %s", exc)
        return {"ok": False, "error": str(exc)}

    facts = data.get("facts") or []
    if isinstance(facts, list) and facts:
        # privacy filter
        safe_facts = []
        for f in facts:
            if not isinstance(f, dict):
                continue
            fact = str(f.get("fact") or "")
            if re.search(r"password|token|api[_-]?key|secret|ssn|mot de passe", fact, re.I):
                continue
            safe_facts.append(f)
        if safe_facts:
            save_facts(learner_id, safe_facts)
    weak = data.get("weak_topics") or []
    mastered = data.get("mastered_topics") or []
    if isinstance(weak, list) or isinstance(mastered, list):
        update_topics(learner_id, list(weak or []), list(mastered or []))
    topic = str(data.get("topic") or "").strip()
    event = str(data.get("event_type") or "none").strip()
    if topic and event not in ("", "none"):
        log_learning(learner_id, topic, event, "auto-extract")

    if merge_profile:
        try:
            merge_profile(
                learner_id,
                {
                    "interests": data.get("interests"),
                    "language": data.get("language"),
                    "teaching_style": data.get("teaching_style"),
                    "level": data.get("level"),
                    "last_mood": data.get("mood"),
                },
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("merge_profile failed: %s", exc)

    ex = data.get("exercise")
    if add_exercise and isinstance(ex, dict) and ex.get("text"):
        try:
            add_exercise(
                learner_id,
                str(ex.get("topic") or topic or "practice"),
                str(ex.get("text"))[:2000],
            )
        except Exception as exc:  # noqa: BLE001
            log.warning("add_exercise failed: %s", exc)

    return {
        "ok": True,
        "facts": len(facts) if isinstance(facts, list) else 0,
        "finetune": bool(data.get("finetune")),
        "topic": topic,
        "event_type": event,
        "mood": data.get("mood"),
    }


async def weekly_summarize_learner(
    call_llm: Callable[..., Awaitable[str]],
    provider: str,
    parse_json: Callable[[str], dict | None],
    db_connect: Callable,
    learner_id: str,
    days: int = 7,
) -> dict[str, Any]:
    since = datetime.now(timezone.utc) - timedelta(days=days)
    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT role, content, created_at FROM chat_messages
                WHERE learner_id = %s AND created_at >= %s
                ORDER BY created_at ASC
                LIMIT 200
                """,
                (learner_id, since),
            )
            rows = list(cur.fetchall())
    if len(rows) < 4:
        return {"ok": False, "detail": "not enough messages"}

    transcript = "\n".join(
        f"{r['role']}: {r['content'][:500]}" for r in rows[-80:]
    )[:12000]
    system = (
        "Summarize this tutoring history for long-term memory. ONLY JSON:\n"
        '{"summary":"...","topics":["..."],"open_loops":["..."],'
        '"student_strengths":["..."],"student_gaps":["..."]}'
    )
    raw = await call_llm(
        provider, system, [{"role": "user", "content": transcript}]
    )
    data = parse_json(raw) or {"summary": raw[:1500], "topics": []}
    summary = str(data.get("summary") or "")[:4000]
    topics = data.get("topics") or []
    if not isinstance(topics, list):
        topics = []
    topics = [str(t)[:80] for t in topics][:20]

    with db_connect() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO conversation_summaries
                  (learner_id, period_start, period_end, summary, topics, meta)
                VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                RETURNING id
                """,
                (
                    learner_id,
                    since,
                    datetime.now(timezone.utc),
                    summary,
                    topics,
                    json.dumps(
                        {
                            "open_loops": data.get("open_loops") or [],
                            "student_strengths": data.get("student_strengths") or [],
                            "student_gaps": data.get("student_gaps") or [],
                        }
                    ),
                ),
            )
            rid = cur.fetchone()["id"]
            # fold gaps into weak_topics lightly
            gaps = data.get("student_gaps") or []
            if isinstance(gaps, list) and gaps:
                cur.execute(
                    "SELECT weak_topics FROM learner_profile WHERE learner_id = %s",
                    (learner_id,),
                )
                row = cur.fetchone() or {}
                weak = list(row.get("weak_topics") or [])
                for g in gaps:
                    g = str(g).strip()
                    if g and g not in weak:
                        weak.append(g)
                cur.execute(
                    """
                    UPDATE learner_profile
                    SET weak_topics = %s, notes = COALESCE(notes,'') || %s, updated_at = NOW()
                    WHERE learner_id = %s
                    """,
                    (
                        weak[:30],
                        f"\n[weekly] {summary[:300]}",
                        learner_id,
                    ),
                )
            conn.commit()
    return {"ok": True, "id": rid, "topics": topics, "summary": summary[:200]}


def get_recent_summaries(db_connect: Callable, learner_id: str, limit: int = 3) -> list[dict]:
    try:
        with db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT summary, topics, created_at, meta
                    FROM conversation_summaries
                    WHERE learner_id = %s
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
    except Exception as exc:  # noqa: BLE001
        log.warning("summaries load failed: %s", exc)
        return []


# ---------- fine-tune corpus ----------

def add_finetune_example(
    db_connect: Callable,
    *,
    source: str,
    user_text: str,
    assistant_text: str,
    system_text: str | None = None,
    quality: float = 1.0,
    meta: dict | None = None,
) -> int | None:
    try:
        with db_connect() as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    INSERT INTO finetune_examples
                      (source, system_text, user_text, assistant_text, quality, meta)
                    VALUES (%s, %s, %s, %s, %s, %s::jsonb)
                    RETURNING id
                    """,
                    (
                        source,
                        system_text,
                        user_text[:8000],
                        assistant_text[:8000],
                        quality,
                        json.dumps(meta or {}),
                    ),
                )
                rid = cur.fetchone()["id"]
                conn.commit()
                return int(rid)
    except Exception as exc:  # noqa: BLE001
        log.warning("finetune example save failed: %s", exc)
        return None


def export_finetune_jsonl(db_connect: Callable, limit: int = 5000) -> list[dict[str, Any]]:
    rows_out: list[dict[str, Any]] = []
    with db_connect() as conn:
        with conn.cursor() as cur:
            # explicit corpus
            try:
                cur.execute(
                    """
                    SELECT source, system_text, user_text, assistant_text, quality
                    FROM finetune_examples
                    ORDER BY quality DESC, created_at DESC
                    LIMIT %s
                    """,
                    (limit,),
                )
                for r in cur.fetchall():
                    messages = []
                    if r.get("system_text"):
                        messages.append({"role": "system", "content": r["system_text"]})
                    messages.append({"role": "user", "content": r["user_text"]})
                    messages.append({"role": "assistant", "content": r["assistant_text"]})
                    rows_out.append({"messages": messages, "source": r["source"]})
            except Exception as exc:  # noqa: BLE001
                log.warning("finetune_examples read failed: %s", exc)

            # knowledge as teach pairs
            try:
                cur.execute(
                    """
                    SELECT subject, title, summary, content
                    FROM knowledge_entries
                    ORDER BY created_at DESC
                    LIMIT %s
                    """,
                    (min(limit, 1000),),
                )
                for r in cur.fetchall():
                    rows_out.append(
                        {
                            "messages": [
                                {
                                    "role": "system",
                                    "content": "You are a TechCrafters tutor. Teach clearly.",
                                },
                                {
                                    "role": "user",
                                    "content": f"Teach me: {r['title']} ({r['subject']})",
                                },
                                {
                                    "role": "assistant",
                                    "content": f"{r['summary']}\n\n{r['content']}"[:6000],
                                },
                            ],
                            "source": "knowledge",
                        }
                    )
            except Exception as exc:  # noqa: BLE001
                log.warning("knowledge export failed: %s", exc)
    return rows_out[:limit]


def build_modelfile(
    base_model: str,
    skills_text: str,
    knowledge_blurbs: list[str],
) -> str:
    """Ollama Modelfile bridge — system prompt bake-in before full LoRA."""
    system = (
        "You are AI Tutor for TechCrafters. Use private skill rules and knowledge.\n\n"
        f"## Skills\n{skills_text[:6000]}\n\n"
        "## Private knowledge highlights\n"
        + "\n".join(f"- {b}" for b in knowledge_blurbs[:30])
    )
    # escape quotes for Modelfile
    system_esc = system.replace('"""', "'''")
    return (
        f"FROM {base_model}\n"
        f'SYSTEM """{system_esc}"""\n'
        "PARAMETER temperature 0.4\n"
    )
