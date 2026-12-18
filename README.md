# CBC Agent (Mwalimu Mkononi backend)

An AI tutoring backend for Kenyan school students, built with FastAPI and LangGraph. It answers questions from curriculum textbook content, runs quizzes, and handles accounts and paid subscriptions through M-Pesa.

## Features

- **Learning mode:** classifies the student's question, retrieves relevant textbook passages by grade and subject, and generates an answer. It can also return an illustration for the concept.
- **Testing mode:** picks facts from the textbook, generates questions, checks answers, gives hints, and tracks mastered topics so they aren't repeated.
- **Conversation memory:** LangGraph state is checkpointed in PostgreSQL, and chat history is capped to keep prompts small. Old checkpoints are trimmed automatically.
- **Accounts and sessions:** registration, login, logout, token refresh, email verification and password reset via Supabase, with per-device sessions.
- **Subscriptions:** free-tier question limit, then a 28-day paid plan through M-Pesa (IntaSend), with a payment callback and polling endpoint.
- **Threads and feedback:** saved conversation threads and a feedback endpoint.
- **Referral reports:** generates monthly referral payout statements as PDFs.
- **Rate limiting:** 10 chat requests per minute per client (slowapi).
- **MCP server:** exposes textbook search, fact picking and image retrieval as tools over streamable HTTP.

## Architecture

```
Client ──► FastAPI (main.py) ──► LangGraph master graph (my_agent/agent.py)
                                   ├─ learning_node  (my_agent/modules/learning.py)
                                   ├─ testing_node   (my_agent/modules/quiz.py)
                                   └─ fallback for unsupported modes

Testing mode ──► MCP server (mcp_interface.py) ──► textbook vector store
Persistence: PostgreSQL (checkpoints, data), Supabase (auth, storage)
```

**Stack:** Python, FastAPI, LangGraph, LangChain, Groq (`openai/gpt-oss-20b`), Google GenAI, PostgreSQL (`asyncpg`, `psycopg`), Supabase, IntaSend (M-Pesa), MCP, Railway.

## Project structure

```
main.py                 FastAPI app, lifespan, /api/v1/chat
mcp_interface.py        MCP server (NairobiStudyHub)
generate_statement.py   Referral payout PDF generator
my_agent/
  agent.py              Master LangGraph assembly and mode routing
  config.py             Environment-based settings
  database.py           Postgres pool, keepalive, checkpoint eviction
  prompts.py            Prompt templates
  modules/              learning.py, quiz.py
  auth/                 Auth routes and session dependencies
  threads/              Conversation threads
  subscription/         M-Pesa subscription logic and routes
  feedback/             Feedback routes
  refferals/            Referral reports and PDF generation
  utils/                LLM client, nodes, state, tools, illustrations
auth_test.py, mpesa_test.py, load_test.py   Test scripts
```

## API overview

| Endpoint | Purpose |
|---|---|
| `POST /api/v1/chat` | Run one agent turn (`user_prompt`, `thread_id`, `mode`, `grade`, `subject`) |
| `/api/v1/auth/*` | register, login, logout, refresh, me, resend-verification, forgot/reset password |
| `/api/v1/threads` | create, list, get messages, delete threads |
| `/api/v1/subscription` | status, poll, initiate payment, payment callback |
| `/api/v1/feedback` | submit feedback |

Chat requests require an authenticated session and an `X-Device-Id` header.

## Getting started

```bash
git clone https://github.com/cepha-create/cbc-agent.git
cd cbc-agent
python -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

Create a `.env` file (never commit it):

```
DATABASE_URL=
SUPABASE_URL=
SUPABASE_KEY=
OPENROUTER_API_KEY=
GROQ_API_KEY=
INTASEND_API_KEY=
INTASEND_BASE_URL=
INTASEND_CALLBACK_URL=
INTASEND_WEBHOOK_CHALLENGE=
MCP_URL=
# Optional: MCP_HOST, MCP_PORT, API_HOST, API_PORT, API_RELOAD, API_WORKERS,
# DB_POOL_MAX_SIZE, MPESA_AMOUNT
```

Run the API and the MCP server in separate terminals:

```bash
python main.py
python mcp_interface.py
```

## Deployment

Deployed on Railway (`railway.toml`) as two services, `api` (`python main.py`) and `mcp` (`python mcp_interface.py`), with restart-on-failure.

## Testing

- `python auth_test.py` for authentication flows
- `python mpesa_test.py --base-url <your-backend-url>` for payment and subscription endpoints
- `python load_test.py` for load testing the chat backend

## Roadmap

- Additional modes beyond learning and testing
