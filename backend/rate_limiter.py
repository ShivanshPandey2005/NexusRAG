import time
from fastapi import Request, HTTPException, status
from backend.memory import memory_service
from backend.config import settings

class RateLimiter:
    """
    Sliding-window Rate Limiter using Redis keys or a local memory fallback.
    Default rate: 60 requests per minute per IP.
    """
    def __init__(self, limit: int = 60, window_seconds: int = 60):
        self.limit = limit
        self.window_seconds = window_seconds
        # Fallback local storage: ip -> list of timestamps
        self.local_history: dict[str, list[float]] = {}

    def is_allowed(self, ip_address: str) -> bool:
        current_time = time.time()
        
        # 1. Use Redis if connected
        if not memory_service.use_redis_fallback:
            try:
                redis_key = f"rate:{ip_address}"
                pipe = memory_service.redis_client.pipeline()
                
                # Remove timestamps older than the window
                pipe.zremrangebyscore(redis_key, 0, current_time - self.window_seconds)
                # Count current window hits
                pipe.zcard(redis_key)
                # Add current hit
                pipe.zadd(redis_key, {str(current_time): current_time})
                # Set expire on the set
                pipe.expire(redis_key, self.window_seconds)
                
                _, count, _, _ = pipe.execute()
                
                return count < self.limit
            except Exception as e:
                print(f"Redis rate limiter exception: {e}. Falling back to memory rate limiter.")
                
        # 2. Local memory fallback
        history = self.local_history.get(ip_address, [])
        # Prune old timestamps
        history = [t for t in history if t > current_time - self.window_seconds]
        
        allowed = len(history) < self.limit
        if allowed:
            history.append(current_time)
            
        self.local_history[ip_address] = history
        return allowed

    async def __call__(self, request: Request):
        # Client IP: X-Forwarded-For is client-appendable and Render sits behind several
        # proxies (so its rightmost entry is an internal hop shared by everyone). Use the
        # single header the edge (Cloudflare on Render) overwrites, configurable via
        # TRUSTED_IP_HEADER; otherwise fall back to the socket peer. Only safe because the
        # service is reachable solely through that edge. Set TRUSTED_IP_HEADER="" to ignore headers.
        header = settings.TRUSTED_IP_HEADER.strip().lower()
        ip = (request.headers.get(header) if header else None) or \
             (request.client.host if request.client else "unknown_ip")
        ip = ip.split(",")[0].strip()
            
        if not self.is_allowed(ip):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Rate limit exceeded. Maximum 60 queries per minute."
            )

# Instantiate rate limiter
rate_limiter = RateLimiter()
