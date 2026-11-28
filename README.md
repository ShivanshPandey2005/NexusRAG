# NexusRAG: Multi-Agent RAG Project

NexusRAG is a RAG (retrieval-augmented generation) project with a FastAPI backend, a LangGraph agent pipeline, a Qdrant vector store and a Next.js interface.

Live: frontend https://nexus-rag-dkkz.vercel.app, backend https://nexusrag-gdd7.onrender.com (free tiers: the backend sleeps when idle, the first request can take about a minute).

## What is real

- **Auth:** accounts in the backend database, PBKDF2 password hashing, signed JWT sessions (`/api/v1/auth/*`).
- **Ingestion:** upload PDF / DOCX / TXT / MD, sentence-aware token chunking, dense (OpenAI embeddings) plus sparse vectors stored in Qdrant. Each user's knowledge bases are namespaced per user.
- **Retrieval:** query expansion, dense + sparse search, reciprocal rank fusion, rerank (Cohere if a key is set, otherwise a local term-overlap reranker).
- **Answering:** a LangGraph pipeline (planner, retriever, reranker, reasoner, citation, validation). The reasoner calls an OpenAI chat model (`LLM_MODEL`, default `gpt-4o-mini`) when `OPENAI_API_KEY` is set and cites passages as `[n]`. The validator rejects answers that cite passages that were not provided. With no key, the backend returns plainly labelled raw excerpts, not a generated answer.
- **Tests:** `pytest backend/tests` (auth, isolation between users, upload sanitizing, LLM path with a fake client, validation retry, rate limiting).

## What is not done yet

- The Dashboard, Graph, Analytics, Observability, Workspaces, Workflows and Settings pages show **sample data** (labelled in the UI). Only Documents, Search and login talk to the backend.
- No evaluation set yet, so there is no accuracy or hallucination score.
- No role-based access control, PII redaction, semantic cache or audit log. No password reset.
- Deleting a document in the UI does not delete its vectors yet.
- Semantic (dense) search runs only when `ALLOW_PAID_OPENAI=1` and `OPENAI_API_KEY` are both set. Otherwise chunks get a meaningless deterministic hash vector (tagged `dense_kind=hash-fallback`, never searched) and queries use sparse BM25 keyword search only. Existing real vectors are never modified. Without Qdrant or Postgres configured, the backend falls back to in-memory / SQLite storage, which is lost on restart (the UI shows this in the sidebar).

## Configuration (backend environment)

| Variable | Purpose |
|---|---|
| `OPENAI_API_KEY` | embeddings and answer generation |
| `LLM_MODEL` | chat model, default `gpt-4o-mini` |
| `AUTH_SECRET` | signs login tokens (32+ chars). Required on Render/production: the app refuses to start without it |
| `DATABASE_URL` | Postgres (users, query logs). Without it SQLite is used and is lost on redeploy |
| `QDRANT_URL` / `QDRANT_API_KEY` (or `QDRANT_HOST`/`QDRANT_PORT`) | vector store |
| `CORS_ORIGINS` | comma-separated allowed origins, e.g. the Vercel URL. Default `*` |
| `TRUSTED_IP_HEADER` | header carrying the real client IP for rate limiting. Default empty (off: all limits use the socket peer). Enable only after verifying your host overwrites it |
| `LLM_DAILY_LIMIT_PER_USER` / `LLM_DAILY_LIMIT_GLOBAL` | max LLM calls per user / in total per day (defaults 30 / 300); beyond that, excerpts are returned |
| `LEGACY_OWNER_EMAIL` | this account can also read knowledge bases uploaded before per-user scoping |
| `COHERE_API_KEY` | optional reranker |

Frontend: `NEXT_PUBLIC_API_URL` = backend URL (see `.env.example`).

## Run locally

```bash
# backend (from repo root)
pip install -r backend/requirements.txt
python -m uvicorn backend.main:app --port 8000
# tests
pip install pytest && python -m pytest backend/tests
# frontend
npm install && NEXT_PUBLIC_API_URL=http://localhost:8000 npm run dev
```

See `DEPLOYMENT_GUIDE.md` for the Vercel + Render deployment.

## License
MIT


Live demo: sample rows in the UI are labeled "(sample)"; uploaded documents are indexed for keyword search.
