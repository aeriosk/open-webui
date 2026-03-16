"""
Smart load balancing for Ollama instances.

Strategies implemented:
- CACHE_AWARE: Route to instances where model is already loaded in VRAM
- ROUND_ROBIN: Simple round-robin across all instances (fallback)
- LEAST_CONNECTIONS: Route to instance with fewest active requests
- LATENCY_BASED: Route to instance with best historical response times
"""

import os
import random
import time
import logging
from typing import Optional, Dict, List, Tuple, Any
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

log = logging.getLogger(__name__)

# Environment variable for default strategy (maintains backward compatibility)
DEFAULT_STRATEGY_ENV = "OLLAMA_LOADBALANCER_STRATEGY"
DEFAULT_STRATEGY = os.environ.get(DEFAULT_STRATEGY_ENV, "round_robin").lower()


class RoutingStrategy(Enum):
    CACHE_AWARE = "cache_aware"
    ROUND_ROBIN = "round_robin"
    LEAST_CONNECTIONS = "least_connections"
    LATENCY_BASED = "latency_based"


@dataclass
class InstanceMetrics:
    """Tracks performance metrics for a single Ollama instance."""
    url_idx: int
    url: str
    active_requests: int = 0
    total_requests: int = 0
    total_latency_ms: float = 0.0
    last_used: float = field(default_factory=time.time)
    error_count: int = 0
    last_error: Optional[float] = None
    
    @property
    def avg_latency_ms(self) -> float:
        if self.total_requests == 0:
            return float('inf')
        return self.total_latency_ms / self.total_requests
    
    @property
    def is_healthy(self) -> bool:
        """Instance is healthy if no recent errors."""
        if self.error_count == 0:
            return True
        # Cool down period after errors (30 seconds)
        if self.last_error and (time.time() - self.last_error) > 30:
            return True
        return False


@dataclass
class LoadedModel:
    """Represents a model loaded in Ollama memory."""
    model: str
    url_idx: int
    expires_at: Optional[float] = None  # Unix timestamp
    size_vram: int = 0
    context_length: int = 0
    
    @property
    def is_loaded(self) -> bool:
        """Check if model is still loaded (not expired)."""
        if self.expires_at is None:
            return True
        return time.time() < self.expires_at
    
    @property
    def time_until_expire(self) -> float:
        """Seconds until model expires."""
        if self.expires_at is None:
            return float('inf')
        return self.expires_at - time.time()


class OllamaLoadBalancer:
    """
    Intelligent load balancer for Ollama instances.
    
    Supports multiple routing strategies. Default is ROUND_ROBIN to maintain
    backward compatibility with existing behavior (random selection).
    
    Set OLLAMA_LOADBALANCER_STRATEGY environment variable to change default:
    - round_robin (default): Simple rotation across instances
    - cache_aware: Prefer instances with model loaded in VRAM
    - least_connections: Route to instance with fewest active requests
    - latency_based: Route based on historical response times
    """
    
    def __init__(self, strategy: RoutingStrategy = RoutingStrategy.CACHE_AWARE):
        self.strategy = strategy
        self._metrics: Dict[int, InstanceMetrics] = {}
        self._loaded_models: Dict[str, List[LoadedModel]] = {}
        self._round_robin_counter: int = 0
        self._lock = None  # Will use asyncio.Lock if needed
    
    def update_instance_metrics(self, url_idx: int, url: str, latency_ms: Optional[float] = None, error: bool = False):
        """Update metrics after a request completes."""
        if url_idx not in self._metrics:
            self._metrics[url_idx] = InstanceMetrics(url_idx=url_idx, url=url)
        
        metrics = self._metrics[url_idx]
        metrics.active_requests = max(0, metrics.active_requests - 1)
        
        if error:
            metrics.error_count += 1
            metrics.last_error = time.time()
        elif latency_ms is not None:
            metrics.total_requests += 1
            metrics.total_latency_ms += latency_ms
            metrics.last_used = time.time()
    
    def start_request(self, url_idx: int, url: str):
        """Track that a request is starting."""
        if url_idx not in self._metrics:
            self._metrics[url_idx] = InstanceMetrics(url_idx=url_idx, url=url)
        self._metrics[url_idx].active_requests += 1
    
    def update_loaded_models(self, models_data: List[Dict], url_idx: int):
        """Update cache of loaded models from /api/ps response."""
        for model_data in models_data:
            model_name = model_data.get("model")
            if not model_name:
                continue
            
            # Parse expires_at
            expires_at = None
            if "expires_at" in model_data:
                try:
                    if isinstance(model_data["expires_at"], str):
                        dt = datetime.fromisoformat(model_data["expires_at"])
                        expires_at = dt.timestamp()
                    else:
                        expires_at = model_data["expires_at"]
                except Exception:
                    pass
            
            loaded = LoadedModel(
                model=model_name,
                url_idx=url_idx,
                expires_at=expires_at,
                size_vram=model_data.get("size_vram", 0),
                context_length=model_data.get("context_length", 0)
            )
            
            if model_name not in self._loaded_models:
                self._loaded_models[model_name] = []
            
            # Update or append
            existing = next((m for m in self._loaded_models[model_name] if m.url_idx == url_idx), None)
            if existing:
                existing.expires_at = loaded.expires_at
                existing.size_vram = loaded.size_vram
                existing.context_length = loaded.context_length
            else:
                self._loaded_models[model_name].append(loaded)
        
        # Clean up expired entries for this url_idx
        for model_list in self._loaded_models.values():
            model_list[:] = [m for m in model_list if m.url_idx != url_idx or m.is_loaded]
    
    def select_instance(
        self, 
        model: str, 
        available_url_idxs: List[int],
        base_urls: List[str]
    ) -> Tuple[int, str]:
        """
        Select the best instance for the given model.
        
        Returns: (url_idx, url)
        """
        if not available_url_idxs:
            raise ValueError("No available instances")
        
        # Initialize metrics for any new instances
        for idx in available_url_idxs:
            if idx not in self._metrics:
                self._metrics[idx] = InstanceMetrics(url_idx=idx, url=base_urls[idx])
        
        # Filter to healthy instances
        healthy_idxs = [
            idx for idx in available_url_idxs 
            if self._metrics.get(idx, InstanceMetrics(url_idx=idx, url="")).is_healthy
        ]
        
        if not healthy_idxs:
            # All unhealthy, use any available (they'll cooldown eventually)
            healthy_idxs = available_url_idxs
        
        # Strategy: CACHE_AWARE (default)
        if self.strategy == RoutingStrategy.CACHE_AWARE:
            return self._cache_aware_select(model, healthy_idxs, base_urls)
        elif self.strategy == RoutingStrategy.LEAST_CONNECTIONS:
            return self._least_connections_select(healthy_idxs, base_urls)
        elif self.strategy == RoutingStrategy.LATENCY_BASED:
            return self._latency_based_select(healthy_idxs, base_urls)
        else:
            return self._round_robin_select(healthy_idxs, base_urls)
    
    def _cache_aware_select(
        self, 
        model: str, 
        available_idxs: List[int],
        base_urls: List[str]
    ) -> Tuple[int, str]:
        """
        Prioritize instances where model is already loaded.
        Falls back to least-connections for unloaded models.
        """
        loaded_instances = self._loaded_models.get(model, [])
        loaded_idxs = [
            m.url_idx for m in loaded_instances 
            if m.url_idx in available_idxs and m.is_loaded
        ]
        
        if loaded_idxs:
            # Among loaded instances, prefer the one with:
            # 1. Most time remaining before expiration (less pressure to use quickly)
            # 2. Least active requests (less loaded)
            loaded_models = [m for m in loaded_instances if m.url_idx in loaded_idxs]
            
            # Score: higher is better
            def score(m: LoadedModel) -> float:
                metrics = self._metrics.get(m.url_idx, InstanceMetrics(url_idx=m.url_idx, url=""))
                time_score = min(m.time_until_expire / 300, 1.0)  # Normalize to 5 min max
                load_score = 1.0 / (1 + metrics.active_requests)  # Inverse of active requests
                return time_score * 0.3 + load_score * 0.7
            
            best = max(loaded_models, key=score)
            return best.url_idx, base_urls[best.url_idx]
        
        # No loaded instances - fall back to least connections
        return self._least_connections_select(available_idxs, base_urls)
    
    def _least_connections_select(
        self, 
        available_idxs: List[int],
        base_urls: List[str]
    ) -> Tuple[int, str]:
        """Select instance with fewest active requests."""
        min_connections = float('inf')
        candidates = []
        
        for idx in available_idxs:
            metrics = self._metrics.get(idx, InstanceMetrics(url_idx=idx, url=""))
            if metrics.active_requests < min_connections:
                min_connections = metrics.active_requests
                candidates = [idx]
            elif metrics.active_requests == min_connections:
                candidates.append(idx)
        
        # Break ties randomly
        selected = random.choice(candidates)
        return selected, base_urls[selected]
    
    def _latency_based_select(
        self, 
        available_idxs: List[int],
        base_urls: List[str]
    ) -> Tuple[int, str]:
        """Select instance with best historical latency."""
        if not any(self._metrics.get(idx, InstanceMetrics(url_idx=idx, url="")).total_requests > 0 
                   for idx in available_idxs):
            # No latency data yet, use round-robin
            return self._round_robin_select(available_idxs, base_urls)
        
        # Prefer lower latency, but weight by active requests
        def score(idx: int) -> float:
            metrics = self._metrics.get(idx, InstanceMetrics(url_idx=idx, url=""))
            latency = metrics.avg_latency_ms
            load_penalty = metrics.active_requests * 100  # 100ms penalty per active request
            return latency + load_penalty
        
        best_idx = min(available_idxs, key=score)
        return best_idx, base_urls[best_idx]
    
    def _round_robin_select(
        self, 
        available_idxs: List[int],
        base_urls: List[str]
    ) -> Tuple[int, str]:
        """Simple round-robin selection."""
        self._round_robin_counter = (self._round_robin_counter + 1) % len(available_idxs)
        selected = available_idxs[self._round_robin_counter]
        return selected, base_urls[selected]
    
    def get_stats(self) -> Dict[str, Any]:
        """Get load balancer statistics for monitoring."""
        return {
            "strategy": self.strategy.value,
            "instances": {
                idx: {
                    "url": m.url,
                    "active_requests": m.active_requests,
                    "total_requests": m.total_requests,
                    "avg_latency_ms": m.avg_latency_ms if m.total_requests > 0 else None,
                    "is_healthy": m.is_healthy,
                }
                for idx, m in self._metrics.items()
            },
            "loaded_models": {
                model: [
                    {
                        "url_idx": m.url_idx,
                        "expires_in": m.time_until_expire,
                        "size_vram": m.size_vram,
                    }
                    for m in instances
                ]
                for model, instances in self._loaded_models.items()
            },
        }


# Global load balancer instance
_load_balancer: Optional[OllamaLoadBalancer] = None


def get_load_balancer(strategy: Optional[RoutingStrategy] = None) -> OllamaLoadBalancer:
    """Get or create the global load balancer instance."""
    global _load_balancer
    if _load_balancer is None:
        # Use environment variable as default, fallback to ROUND_ROBIN for backward compatibility
        if strategy is None:
            try:
                strategy = RoutingStrategy(DEFAULT_STRATEGY)
            except ValueError:
                log.warning(f"Invalid {DEFAULT_STRATEGY_ENV}={DEFAULT_STRATEGY}, using round_robin")
                strategy = RoutingStrategy.ROUND_ROBIN
        _load_balancer = OllamaLoadBalancer(strategy=strategy)
    elif strategy is not None:
        _load_balancer.strategy = strategy
    return _load_balancer


def set_load_balancer_strategy(strategy: RoutingStrategy):
    """Change the routing strategy at runtime."""
    lb = get_load_balancer()
    lb.strategy = strategy
    log.info(f"Load balancer strategy changed to: {strategy.value}")


class RequestTracker:
    """
    Context manager for tracking request lifecycle.
    Automatically decrements active_requests when the request completes.
    """
    def __init__(self, url_idx: int, url: str):
        self.url_idx = url_idx
        self.url = url
        self.lb = get_load_balancer()
        self.start_time: Optional[float] = None
    
    async def __aenter__(self):
        self.start_time = time.time()
        self.lb.start_request(self.url_idx, self.url)
        return self
    
    async def __aexit__(self, exc_type, exc_val, exc_tb):
        latency_ms = (time.time() - self.start_time) * 1000 if self.start_time else None
        self.lb.update_instance_metrics(
            self.url_idx, 
            self.url, 
            latency_ms=latency_ms, 
            error=exc_type is not None
        )


def track_request(url_idx: int, url: str):
    """
    Create a context manager to track a request's lifecycle.
    
    Usage:
        async with track_request(url_idx, url):
            # Make request
            pass
    """
    return RequestTracker(url_idx, url)


async def wrap_stream_with_tracking(stream_generator, url_idx: int, url: str):
    """
    Wrap a streaming generator to track request completion.
    Decrements active_requests when the stream ends (success or error).
    
    Usage:
        stream = send_post_request(...)
        return wrap_stream_with_tracking(stream, url_idx, url)
    """
    lb = get_load_balancer()
    lb.start_request(url_idx, url)
    start_time = time.time()
    
    try:
        async for chunk in stream_generator:
            yield chunk
    except Exception:
        latency_ms = (time.time() - start_time) * 1000
        lb.update_instance_metrics(url_idx, url, latency_ms=latency_ms, error=True)
        raise
    else:
        latency_ms = (time.time() - start_time) * 1000
        lb.update_instance_metrics(url_idx, url, latency_ms=latency_ms, error=False)