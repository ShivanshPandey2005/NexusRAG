import time
import os
import shutil
import logging
from typing import List, Dict, Any, Optional
from fastapi import FastAPI, UploadFile, File, Form, Depends, HTTPException, status, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from backend.config import settings
from backend.logging_config import setup_logging
from backend.rate_limiter import rate_limiter
from backend.parsers import parse_pdf, parse_docx, parse_txt_md, extract_metadata
from backend.chunker import chunk_text
from backend.vector_store import vector_store
from backend.multi_agent import execute_multi_agent_query
from backend.memory import memory_service
from backend.auth import current_user, create_user, authenticate, sign_token, scope_kb
import re
import uuid

# 1. Initialize Logging
setup_logging(production=os.getenv("NODE_ENV") == "production")
logger = logging.getLogger("nexusrag")

# 2. FastAPI Application Setup
app = FastAPI(
    title="NexusRAG Backend API",
    description="Enterprise Knowledge Intelligence Platform Retrieval API Engine",
    version="1.0.0"
)

# CORS Middlewares
app.add_middleware(
    CORSMiddleware,
    allow_origins=[o.strip() for o in settings.CORS_ORIGINS.split(",") if o.strip()],
    allow_credentials=settings.CORS_ORIGINS.strip() != "*",
    allow_methods=["*"],
    allow_headers=["*"],
)

# 3. Global Exception Handlers
@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    logger.error(f"HTTP error {exc.status_code}: {exc.detail}")
    return JSONResponse(
        status_code=exc.status_code,
        content={"success": False, "error": exc.detail}
    )

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    logger.exception("Unhandle global error occurred")
    return JSONResponse(
        status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
        content={"success": False, "error": "Internal server processing error. Check backend logs."}
    )

# 4. Request Models
class QueryRequest(BaseModel):
    query: str
    kb_id: str
    kb_ids: Optional[List[str]] = None  # search several KBs ("all collections")
    conversation_id: Optional[str] = "conv-default"

class SignupRequest(BaseModel):
    name: str
    email: str
    password: str

class LoginRequest(BaseModel):
    email: str
    password: str

# 5. Core API Endpoints (Prefix Versioned `/api/v1`)

@app.post("/api/v1/auth/signup", dependencies=[Depends(rate_limiter)], tags=["Auth"])
async def signup(req: SignupRequest):
    user = create_user(req.name, req.email, req.password)
    return {"success": True, "token": sign_token(user["id"], user["email"], user["name"]), "user": user}

@app.post("/api/v1/auth/login", dependencies=[Depends(rate_limiter)], tags=["Auth"])
async def login(req: LoginRequest):
    user = authenticate(req.email, req.password)
    return {"success": True, "token": sign_token(user["id"], user["email"], user["name"]), "user": user}

@app.get("/api/v1/auth/me", tags=["Auth"])
async def me(user: dict = Depends(current_user)):
    return {"success": True, "user": user}

@app.get("/health", tags=["Monitoring"])
async def health_check():
    """Health diagnostics. "healthy" only when every store is real and persistent; any
    in-memory/SQLite fallback (including a configured-but-unreachable Qdrant) is "degraded"
    and reported as non-persistent so a green status never hides disappearing data."""
    qdrant_configured = bool(settings.QDRANT_URL)
    qdrant_ok = not vector_store.use_fallback
    if qdrant_ok:
        try:
            vector_store.client.get_collections()
        except Exception:
            qdrant_ok = False
    redis_ok = not memory_service.use_redis_fallback
    if redis_ok:
        try:
            memory_service.redis_client.ping()
        except Exception:
            redis_ok = False
    postgres_ok = not memory_service.use_sqlite_fallback
    persistent = qdrant_ok and postgres_ok
    return {
        "status": "healthy" if (qdrant_ok and redis_ok and postgres_ok) else "degraded",
        "persistent": persistent,
        "timestamp": time.time(),
        "database": {
            "postgres": "connected" if postgres_ok else "sqlite_fallback",
            "redis": "connected" if redis_ok else "memory_fallback"
        },
        "vector_store": {
            "qdrant": "connected" if qdrant_ok else ("unreachable_memory_fallback" if qdrant_configured else "memory_fallback")
        },
        "api_version": "v1"
    }

@app.post("/api/v1/ingest/upload", dependencies=[Depends(rate_limiter)], tags=["Ingestion"])
async def upload_document(
    kb_id: str = Form(...),
    kb_name: str = Form(...),
    file: UploadFile = File(...),
    user: dict = Depends(current_user)
):
    """
    Accepts document uploads, parses content, splits into semantic chunks,
    generates dense/sparse embeddings, and indexes in Qdrant.
    """
    # Never trust the client filename: keep only its basename for display and
    # write to a server-generated temp path (prevents path traversal).
    safe_name = re.sub(r"[^A-Za-z0-9._ -]", "_", os.path.basename((file.filename or "").replace("\\", "/"))) or "upload"
    ext = os.path.splitext(safe_name)[1].lower()
    if ext not in (".pdf", ".docx", ".doc", ".txt", ".md"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type '{ext}'. Supported: PDF, DOCX, TXT, MD"
        )
    logger.info(f"Received file upload: {safe_name} for KB: {kb_name} ({kb_id}) from {user['id']}")
    scoped_kb = scope_kb(user["id"], kb_id)

    temp_dir = os.path.join(os.getcwd(), "temp_uploads")
    os.makedirs(temp_dir, exist_ok=True)
    temp_file_path = os.path.join(temp_dir, f"{uuid.uuid4().hex}{ext}")
    
    try:
        size = 0
        with open(temp_file_path, "wb") as f:
            while True:
                block = file.file.read(1024 * 1024)
                if not block:
                    break
                size += len(block)
                if size > settings.MAX_UPLOAD_BYTES:
                    raise HTTPException(status_code=413, detail="File too large")
                f.write(block)
            
        # 1. Parse File Content based on extension
        if ext == ".pdf":
            content = parse_pdf(temp_file_path)
        elif ext in [".docx", ".doc"]:
            content = parse_docx(temp_file_path)
        elif ext in [".txt", ".md"]:
            content = parse_txt_md(temp_file_path)
        else:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=f"Unsupported file type '{ext}'. Supported: PDF, DOCX, TXT, MD"
            )
            
        if not content.strip():
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="The uploaded file contains no readable text."
            )

        # 2. Extract Document Metadata
        metadata = extract_metadata(content, safe_name)
        
        # 3. Split content into semantic chunks
        chunks = chunk_text(content)
        
        # 4. Generate Embeddings & Upsert to Vector Store
        metadata_base = {
            "kb_name": kb_name,
            "name": safe_name,
            "type": ext.lstrip("."),
            "author": metadata["author"],
            "title": metadata["title"],
            "description": metadata["description"]
        }
        
        vector_store.upsert_chunks(
            collection_name="nexusrag",
            chunks=chunks,
            kb_id=scoped_kb,
            doc_id=f"doc-{uuid_hex()}",
            metadata_base=metadata_base
        )
        
        logger.info(f"Successfully vectorized document: {safe_name}. Generated {len(chunks)} chunks.")
        
        return {
            "success": True,
            "filename": safe_name,
            "chunk_count": len(chunks),
            "metadata": metadata
        }
    except Exception as e:
        logger.exception(f"Ingestion failed for file: {safe_name}")
        raise
    finally:
        # Clean up temp file
        if os.path.exists(temp_file_path):
            os.remove(temp_file_path)

@app.post("/api/v1/query", dependencies=[Depends(rate_limiter)], tags=["Search"])
async def run_query(request: QueryRequest, user: dict = Depends(current_user)):
    """
    Executes a multi-agent retrieval and reasoning graph query (LangGraph supervisor pattern).
    """
    logger.info(f"Received query request on collection: {request.kb_id}")
    
    # 1. Execute Multi-Agent Graph Loop
    requested = request.kb_ids or [request.kb_id]
    if len(requested) > 50:
        raise HTTPException(status_code=400, detail="Too many knowledge bases")
    search_ids = [scope_kb(user["id"], k) for k in requested]
    if settings.LEGACY_OWNER_EMAIL and user["email"].lower() == settings.LEGACY_OWNER_EMAIL:
        search_ids += requested  # pre-auth unscoped data, owner only
    result = execute_multi_agent_query(
        query=request.query,
        kb_ids=search_ids,
        user_id=user["id"],
        kb_id=search_ids[0],
        conversation_id=f"{user['id']}:{request.conversation_id}"
    )
    
    # 2. Return payload with answers, citations, and agent timeline logs
    return {
        "success": True,
        "query": result["query"],
        "response": result["response"],
        "latency_ms": result["latency_ms"],
        "citations": result["citations"],
        "trace_logs": result["trace_logs"],
        "generation_mode": result["generation_mode"],
        "tokens_used": result["tokens_used"]
    }

@app.get("/api/v1/observability/metrics", tags=["Observability"])
async def get_observability_metrics(user: dict = Depends(current_user)):
    """Real aggregates computed from logged queries (latency, estimated tokens, count)."""
    return {"success": True, "metrics": memory_service.get_query_metrics(user["id"])}

def uuid_hex() -> str:
    import uuid
    return uuid.uuid4().hex[:12]
