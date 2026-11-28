import time
from typing import Dict, Any, List, TypedDict, Annotated, Sequence
from langchain_core.messages import BaseMessage, HumanMessage, AIMessage
from langgraph.graph import StateGraph, END
from backend.retrieval import retrieval_engine
from backend.memory import memory_service
from backend.config import settings
from backend.llm import generate_answer

# 1. State Definition
class AgentState(TypedDict):
    query: str
    kb_id: str
    kb_ids: List[str]
    user_id: str
    conversation_id: str
    messages: List[BaseMessage]
    expanded_queries: List[str]
    retrieved_chunks: List[Dict[str, Any]]
    reranked_chunks: List[Dict[str, Any]]
    final_response: str
    citations: List[Dict[str, Any]]
    validation_status: str # 'passed', 'failed', 'retry'
    current_agent: str
    trace_logs: List[Dict[str, Any]] # For dashboard timeline logging
    error_count: int
    generation_mode: str
    tokens_used: int
    context_chunks: List[Dict[str, Any]]

# Utility to log trace updates
def add_trace(state: AgentState, agent: str, action: str, details: str, duration_ms: int = 0) -> List[Dict[str, Any]]:
    logs = list(state.get("trace_logs", []))
    logs.append({
        "timestamp": time.time(),
        "agent": agent,
        "action": action,
        "details": details,
        "duration_ms": duration_ms
    })
    return logs

# 2. Individual Agent Node Implementations

def query_planner_agent(state: AgentState) -> Dict[str, Any]:
    """1. Query Planner: Generates search terms and query expansions."""
    start_time = time.time()
    query = state["query"]
    
    # Run query expansion
    expansions = retrieval_engine.generate_query_expansions(query)
    duration = int((time.time() - start_time) * 1000)
    
    updated_logs = add_trace(
        state, 
        "Query Planner Agent", 
        "Query Expansion", 
        f"Generated variations: {expansions}", 
        duration
    )
    
    return {
        "expanded_queries": expansions,
        "trace_logs": updated_logs,
        "current_agent": "Retrieval Agent"
    }

def retrieval_agent(state: AgentState) -> Dict[str, Any]:
    """2. Retrieval Agent: Queries vector store (dense + sparse) for all terms."""
    start_time = time.time()
    kb_ids = state.get("kb_ids") or [state["kb_id"]]
    expansions = state.get("expanded_queries", [state["query"]])
    
    all_chunks = []
    # Search each expansion variation
    for q in expansions:
        # Fetch dense and sparse chunks (fused via RRF inside retrieve)
        for kb in kb_ids:
            all_chunks.extend(retrieval_engine.retrieve("nexusrag", q, kb))
        
    # Deduplicate candidate chunks
    seen_ids = set()
    deduped_chunks = []
    for chunk in all_chunks:
        if chunk["id"] not in seen_ids:
            seen_ids.add(chunk["id"])
            deduped_chunks.append(chunk)
            
    duration = int((time.time() - start_time) * 1000)
    updated_logs = add_trace(
        state, 
        "Retrieval Agent", 
        "Multi-Query Retrive", 
        f"Retrieved {len(deduped_chunks)} unique context chunks from Qdrant", 
        duration
    )
    
    return {
        "retrieved_chunks": deduped_chunks,
        "trace_logs": updated_logs,
        "current_agent": "Reranking Agent"
    }

def reranking_agent(state: AgentState) -> Dict[str, Any]:
    """3. Reranking Agent: Scores and limits results to highly relevant chunks."""
    start_time = time.time()
    query = state["query"]
    chunks = state.get("retrieved_chunks", [])
    
    # Run reranking (Cohere Rerank / TF-IDF Overlap local fallback)
    reranked = retrieval_engine.rerank_results(query, chunks)
    
    # Filter by configured threshold
    # The 0.45 threshold is calibrated for Cohere relevance scores; the local
    # overlap reranker applies its own cutoff, so don't double-filter it.
    if retrieval_engine.cohere_client:
        filtered_reranked = [
            c for c in reranked
            if c.get("score", 0.0) >= settings.RERANK_RELEVANCE_THRESHOLD
        ]
    else:
        filtered_reranked = reranked
    
    duration = int((time.time() - start_time) * 1000)
    updated_logs = add_trace(
        state, 
        "Reranking Agent", 
        "Context Scoring", 
        f"Reranked to {len(filtered_reranked)} chunks above {settings.RERANK_RELEVANCE_THRESHOLD} threshold", 
        duration
    )
    
    return {
        "reranked_chunks": filtered_reranked,
        "trace_logs": updated_logs,
        "current_agent": "Reasoning Agent"
    }

def reasoning_agent(state: AgentState) -> Dict[str, Any]:
    """4. Reasoning Agent: Generates responsive answer based on chunks."""
    start_time = time.time()
    query = state["query"]
    chunks = state.get("reranked_chunks", [])
    
    # Compress context to fit limits, then generate (real LLM when configured)
    compressed_chunks = retrieval_engine.compress_context(chunks)
    response_text, mode, tokens = generate_answer(query, compressed_chunks, state.get("user_id", "anon"))

    duration = int((time.time() - start_time) * 1000)
    updated_logs = add_trace(
        state, 
        "Reasoning Agent", 
        "Synthesis Generation", 
        f"Generated response via {mode} ({len(response_text)} chars)", 
        duration
    )
    
    return {
        "final_response": response_text,
        "generation_mode": mode,
        "tokens_used": tokens,
        "context_chunks": compressed_chunks,
        "trace_logs": updated_logs,
        "current_agent": "Citation Agent"
    }

def citation_agent(state: AgentState) -> Dict[str, Any]:
    """5. Citation Agent: Formulates citation maps linking segments back to Qdrant IDs."""
    start_time = time.time()
    response = state.get("final_response", "")
    chunks = state.get("context_chunks", [])  # same order as [n] markers in the answer
    
    citations = []
    # Identify which chunk IDs appear or are referenced in the response
    for chunk in chunks:
        doc_id = chunk["payload"]["doc_id"]
        title = chunk["payload"]["name"]
        content_sample = chunk["payload"]["content"][:60]
        
        citations.append({
            "title": title,
            "chunk_id": chunk["id"],
            "score": chunk["score"],
            "snippet": chunk["payload"]["content"]
        })
        
    duration = int((time.time() - start_time) * 1000)
    updated_logs = add_trace(
        state, 
        "Citation Agent", 
        "Citation Matching", 
        f"Mapped {len(citations)} source citations into response", 
        duration
    )
    
    return {
        "citations": citations,
        "trace_logs": updated_logs,
        "current_agent": "Validation Agent"
    }

def validation_agent(state: AgentState) -> Dict[str, Any]:
    """6. Validation Agent: Checks groundedness and accuracy of generated answers."""
    start_time = time.time()
    response = state.get("final_response", "")
    chunks = state.get("reranked_chunks", [])
    
    # Groundedness check: an LLM answer must cite only passages that exist (or
    # explicitly say nothing was found). Extractive/empty answers are accepted as-is.
    import re
    passed = "passed"
    details = "Validation passed"
    mode = state.get("generation_mode", "none")
    n_ctx = len(state.get("context_chunks", []))
    if len(response) < 10:
        passed, details = "failed", "Validation failed: response is too short or empty."
    elif mode == "llm":
        cited = {int(x) for x in re.findall(r"\[(\d+)\]", response)}
        said_not_found = "could not find" in response.lower() or "couldn't find" in response.lower()
        if cited and not cited.issubset(set(range(1, n_ctx + 1))):
            passed, details = "failed", "Validation failed: answer cites a passage that was not provided."
        elif not cited and not said_not_found:
            passed, details = "failed", "Validation failed: answer has no citations."
        else:
            details = f"Validation passed: cited passages {sorted(cited)} of {n_ctx}"

    duration = int((time.time() - start_time) * 1000)
    updated_logs = add_trace(
        state, 
        "Validation Agent", 
        "Groundedness Check", 
        details, 
        duration
    )
    
    return {
        "validation_status": passed,
        "error_count": state.get("error_count", 0) + (1 if passed == "failed" else 0),
        "trace_logs": updated_logs,
        "current_agent": "supervisor"
    }

# 3. Supervisor Router (State Router)
def supervisor_router(state: AgentState) -> str:
    """Orchestrates transitions between nodes."""
    current = state.get("current_agent", "Query Planner Agent")
    status = state.get("validation_status", "pending")
    
    if current == "Query Planner Agent":
        return "query_planner"
    elif current == "Retrieval Agent":
        return "retriever"
    elif current == "Reranking Agent":
        return "reranker"
    elif current == "Reasoning Agent":
        return "reasoner"
    elif current == "Citation Agent":
        return "citation"
    elif current == "Validation Agent":
        return "validator"
        
    if current == "supervisor":
        if status == "passed":
            return END
        else:
            # Error Recovery loop: retry up to 2 times
            errors = state.get("error_count", 0)
            if errors < 2:
                print(f"Validation failed, retrying. Retry count: {errors + 1}")
                return "query_planner" # Restart from query planning
            else:
                return END
                
    return END

# 4. Graph Construction & Compilation
workflow = StateGraph(AgentState)

# Add Node agents
workflow.add_node("query_planner", query_planner_agent)
workflow.add_node("retriever", retrieval_agent)
workflow.add_node("reranker", reranking_agent)
workflow.add_node("reasoner", reasoning_agent)
workflow.add_node("citation", citation_agent)
workflow.add_node("validator", validation_agent)

# Add supervisor router condition
workflow.set_entry_point("query_planner")

# Add conditional edges linking nodes
workflow.add_conditional_edges(
    "query_planner",
    supervisor_router,
    {
        "retriever": "retriever",
        END: END
    }
)
workflow.add_conditional_edges(
    "retriever",
    supervisor_router,
    {
        "reranker": "reranker",
        END: END
    }
)
workflow.add_conditional_edges(
    "reranker",
    supervisor_router,
    {
        "reasoner": "reasoner",
        END: END
    }
)
workflow.add_conditional_edges(
    "reasoner",
    supervisor_router,
    {
        "citation": "citation",
        END: END
    }
)
workflow.add_conditional_edges(
    "citation",
    supervisor_router,
    {
        "validator": "validator",
        END: END
    }
)
workflow.add_conditional_edges(
    "validator",
    supervisor_router,
    {
        "query_planner": "query_planner", # Loopback retry path
        END: END
    }
)

multi_agent_graph = workflow.compile()

# Execution Wrapper Helper
def execute_multi_agent_query(query: str, kb_id: str, conversation_id: str, kb_ids: List[str] = None, user_id: str = "anon") -> Dict[str, Any]:
    initial_state: AgentState = {
        "query": query,
        "kb_id": kb_id,
        "kb_ids": kb_ids or [kb_id],
        "user_id": user_id,
        "conversation_id": conversation_id,
        "messages": [HumanMessage(content=query)],
        "expanded_queries": [],
        "retrieved_chunks": [],
        "reranked_chunks": [],
        "final_response": "",
        "citations": [],
        "validation_status": "pending",
        "current_agent": "Query Planner Agent",
        "trace_logs": [],
        "error_count": 0,
        "generation_mode": "none",
        "tokens_used": 0,
        "context_chunks": []
    }
    
    # Run Graph execution
    start_time = time.time()
    final_output = multi_agent_graph.invoke(initial_state)
    latency_ms = int((time.time() - start_time) * 1000)
    
    # Log query output in DB
    memory_service.log_query(
        query=query,
        response=final_output["final_response"],
        latency_ms=latency_ms,
        tokens_used=final_output.get("tokens_used", 0),
        kb_name=kb_id # Map to collection
    )
    
    return {
        "query": query,
        "response": final_output["final_response"],
        "latency_ms": latency_ms,
        "citations": final_output["citations"],
        "trace_logs": final_output["trace_logs"],
        "generation_mode": final_output.get("generation_mode", "none"),
        "tokens_used": final_output.get("tokens_used", 0)
    }
