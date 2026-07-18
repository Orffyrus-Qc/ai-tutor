# AI Tutor

Personal teaching AI with Discord, long-term memory, idle knowledge growth, a code sandbox, and optional local Ollama models.

## Features

- **Discord bot** front-end (`discord-bridge`) with resilient retries (typing / send failures don’t kill replies)
- **Personal memory** (Postgres: profile, facts, chat history, weekly summaries)
- **Advanced personalization** (level, language, interests, teaching style, mood)
- **Follow-ups** (pending exercises + check-in drafts when idle)
- **Private TechCrafters knowledge** grown during low CPU (idle-grower)
- **Self-editing skills** (`/skills`, skill files under `data/skills`)
- **Inner compass** (teaching good will / dialectic habits without name-dropping)
- **Code sandbox** (ephemeral Docker runs for Python / JavaScript)
- **Web search / fetch** tools
- **n8n** optional (`USE_N8N=true`); live bot defaults to tutor-core
- **Fine-tune bridge** (export `train.jsonl` + Ollama Modelfile)
- **Local LLM** via Ollama (default `qwen2.5:14b`) or cloud APIs

## Architecture

```
Discord → discord-bridge → tutor-core
                              ├─ Postgres memory + knowledge + exercises
                              ├─ Skills (self-edited teaching policy)
                              ├─ sandbox (run Python/JS)
                              └─ Ollama / cloud LLM + web tools

idle-grower (low CPU for a while)
    → grow private knowledge
    → weekly conversation summaries
    → follow-up check-in drafts
```

Optional path: Discord → n8n webhook → tutor-core (`USE_N8N=true`).

## Requirements

- Docker Desktop
- (Optional) [Ollama](https://ollama.com) with a model, e.g. `ollama pull qwen2.5:14b`
- Discord bot token ([Developer Portal](https://discord.com/developers/applications))

## Quick start

### 1) Configure secrets

```bash
cp .env.example .env
# edit .env — set DISCORD_BOT_TOKEN, passwords, LLM provider
```

### 2) Start core stack

```bash
docker compose up -d --build postgres qdrant sandbox tutor-core idle-grower n8n
```

### 3) Discord bridge

1. Create a bot, enable **Message Content Intent**
2. Invite bot to your server (Send Messages, View Channel, Read History)
3. Put the token and channel id in `.env` (or channel name for auto-match)
4. Start the bridge:

```bash
docker compose up -d --build discord-bridge
```

On Windows:

```powershell
.\scripts\finish-discord.ps1 -BotToken "YOUR_TOKEN"
```

### 4) Chat

In the configured channel:

```text
hello tutor
```

or:

```text
!tutor explain for-loops and run a short Python example
```

## Learning (how the tutor “grows”)

| Mechanism | What changes |
|-----------|----------------|
| Chat memory extract | Facts, level, interests, mood, exercises (background) |
| Idle knowledge grow | New private TechCrafters notes in Postgres |
| Weekly summaries | Long-term conversation rollups per learner |
| Skills | Teaching policy files the tutor can update |
| Fine-tune export | `W:\ai-tutor\data\finetune\train.jsonl` + Modelfile |

```powershell
# List private knowledge
Invoke-RestMethod http://localhost:8090/knowledge

# Build Ollama Modelfile + JSONL corpus
.\scripts\export_finetune.ps1
```

**Note:** Continuous learning is primarily **external memory + skills**, not live weight rewrites. Full LoRA uses exported `train.jsonl` with an external trainer.

## Ports

| Service       | URL / port              |
|---------------|--------------------------|
| n8n (tutor)   | http://localhost:5679    |
| tutor-core    | http://localhost:8090    |
| sandbox       | http://localhost:8089    |
| Qdrant        | http://localhost:6333    |
| Postgres      | localhost:5432           |

(Port **5679** avoids clashing with another n8n on 5678.)

## LLM options

| `LLM_PROVIDER` | Notes |
|----------------|--------|
| `ollama` (default) | Local free model via `OLLAMA_MODEL` |
| `gemini` | Needs `GEMINI_API_KEY` |
| `deepseek` | Needs `DEEPSEEK_API_KEY` |
| `xai` | Needs `XAI_API_KEY` (Grok) |
| `auto` | First available among keys / Ollama |

## Idle grower knobs

| Variable | Default | Meaning |
|----------|---------|---------|
| `IDLE_GROWER_ENABLED` | true | Master switch |
| `IDLE_CPU_MAX_PCT` | 30 | CPU must stay low |
| `IDLE_SAMPLES_REQUIRED` | 6 | ~3 min at 30s samples |
| `IDLE_GROW_COOLDOWN_SEC` | 3600 | Max ~1 knowledge grow / hour |

## Project layout

```
ai-tutor/
  docker-compose.yml
  tutor-core/          # chat API, memory, knowledge, skills, fine-tune APIs
  discord-bridge/      # resilient Discord bot
  idle-grower/         # low-resource knowledge growth + summaries
  sandbox/runner/      # code execution API
  n8n/workflows/       # importable webhook flow
  init-db/             # Postgres schema
  assets/              # bot avatar / banner
  scripts/             # helpers (Windows-friendly)
  docs/                # drop curriculum materials here
```

## Assets

- `assets/discord-bot-avatar.jpg` — profile picture
- `assets/discord-bot-banner.jpg` — profile banner

## Security notes

- Never commit `.env` (gitignored). Use `.env.example` as a template.
- Runtime data (`data/`) is gitignored.
- If a bot token was ever shared, **reset it** in the Discord Developer Portal.
- Sandbox runs untrusted snippets in isolated containers with limits.

## License

MIT
