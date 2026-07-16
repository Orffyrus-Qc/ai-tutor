# AI Tutor

Personal teaching AI with Discord, long-term memory, a code sandbox, and optional local Ollama models.

## Features

- **Discord bot** front-end (`discord-bridge`)
- **Personal memory** (Postgres profiles, facts, chat history)
- **Code sandbox** (ephemeral Docker runs for Python / JavaScript; network optional)
- **Web search / fetch** tools for live info
- **n8n** included for workflows (optional; chat can go straight to tutor-core)
- **Local LLM** via Ollama (default) or cloud APIs (Gemini / DeepSeek / xAI)

## Architecture

```
Discord → discord-bridge → tutor-core
                              ├─ Postgres memory
                              ├─ Qdrant (ready for curriculum RAG)
                              ├─ sandbox (run Python/JS)
                              └─ Ollama or cloud LLM + web tools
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
docker compose up -d --build postgres qdrant sandbox tutor-core n8n
```

### 3) Discord bridge

1. Create a bot, enable **Message Content Intent**
2. Invite bot to your server (Send Messages, View Channel, Read History)
3. Put the token and channel id in `.env` (or channel name for auto-match)
4. Start the bridge:

```bash
docker compose up -d --build discord-bridge
```

On Windows you can also run:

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

## Ports

| Service     | URL / port              |
|------------|--------------------------|
| n8n        | http://localhost:5679    |
| tutor-core | http://localhost:8090    |
| sandbox    | http://localhost:8089    |
| Qdrant     | http://localhost:6333    |
| Postgres   | localhost:5432           |

(Port **5679** avoids clashing with another n8n on 5678; change in compose if you like.)

## LLM options

| `LLM_PROVIDER` | Notes |
|----------------|--------|
| `ollama` (default) | Local free model via `OLLAMA_MODEL` |
| `gemini` | Needs `GEMINI_API_KEY` |
| `deepseek` | Needs `DEEPSEEK_API_KEY` |
| `xai` | Needs `XAI_API_KEY` (Grok) |
| `auto` | First available among keys / Ollama |

## Project layout

```
ai-tutor/
  docker-compose.yml
  tutor-core/          # chat API, memory, tools
  discord-bridge/      # Discord bot
  sandbox/runner/      # code execution API
  n8n/workflows/       # importable webhook flow
  init-db/             # Postgres schema
  scripts/             # helpers (Windows-friendly)
  docs/                # drop curriculum materials here
```

## Security notes

- Never commit `.env` (gitignored). Use `.env.example` as a template.
- The code sandbox runs untrusted snippets in isolated containers with limits; still review what you enable (`SANDBOX_NETWORK_ENABLED`).
- If a bot token was ever shared, **reset it** in the Discord Developer Portal.

## License

MIT
