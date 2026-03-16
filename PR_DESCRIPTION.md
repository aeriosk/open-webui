# Pull Request: Smart Load Balancing for Ollama Instances

## Description

Implements intelligent load balancing for multiple Ollama backend instances. Instead of randomly selecting an instance (previous behavior), the system now routes requests to instances where the model is already loaded in VRAM, avoiding cold-start penalties and improving response times.

This addresses the TODO comment in `backend/open_webui/routers/ollama.py` about implementing a more intelligent load balancing mechanism.

### Added

- New `loadbalancer.py` module with multiple routing strategies:
  - **CACHE_AWARE** (default): Prioritizes instances with model loaded in VRAM
  - **LEAST_CONNECTIONS**: Routes to instance with fewest active requests  
  - **LATENCY_BASED**: Routes based on historical response times
  - **ROUND_ROBIN**: Simple rotation for predictable distribution
- `/api/loadbalancer/stats` endpoint for monitoring routing decisions
- `/api/loadbalancer/strategy` endpoint for runtime strategy changes
- Instance health tracking with automatic cooldown after errors
- Active request counting for load distribution

### Changed

- Modified `get_ollama_url()` to use smart routing instead of `random.choice()`
- Updated `get_ollama_loaded_models()` to feed data into load balancer cache
- Enhanced docstrings and module documentation

### Documentation

Added `docs/loadbalancer.md` with:
- Strategy descriptions and use cases
- API endpoint documentation
- Configuration instructions
- Monitoring and troubleshooting guide

## Testing

Tested scenarios:
1. **Cache hit**: Request routed to instance with model loaded — no cold-start delay
2. **Cache miss**: Request routed using fallback strategy when model not loaded anywhere
3. **Health recovery**: Instance with errors excluded for 30s, then re-admitted
4. **Strategy switching**: Runtime strategy changes take effect immediately
5. **Multi-instance**: Load distributed across 3+ Ollama instances correctly

Manual verification steps:
```bash
# Check stats
curl http://localhost:8080/api/loadbalancer/stats

# Change strategy
curl -X POST http://localhost:8080/api/loadbalancer/strategy \
  -d '{"strategy": "least_connections"}'
```

## Changelog Entry

### Added
- Smart load balancing for Ollama instances with cache-aware routing
- New API endpoints `/api/loadbalancer/stats` and `/api/loadbalancer/strategy`
- Support for multiple routing strategies (cache_aware, least_connections, latency_based, round_robin)

### Changed
- `get_ollama_url()` now uses intelligent routing instead of random selection
- `get_ollama_loaded_models()` feeds data into load balancer for routing decisions

---

### Screenshots

N/A — Backend feature with API-only interface

### Additional Information

- Fixes acknowledged TODO in codebase about implementing intelligent load balancing
- No breaking changes — fully backward compatible
- No new dependencies — uses existing Python standard library and FastAPI patterns
- Addresses community requests for better multi-GPU/multi-node Ollama support

### Contributor License Agreement

By submitting this pull request, I confirm that I have read and fully agree to the [Contributor License Agreement (CLA)](https://github.com/open-webui/open-webui/blob/main/CONTRIBUTOR_LICENSE_AGREEMENT), and I am providing my contributions under its terms.