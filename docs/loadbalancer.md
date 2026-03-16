# Smart Load Balancing for Ollama

Open WebUI now includes intelligent load balancing for multiple Ollama instances, routing requests to the most optimal backend based on model cache status and instance performance.

## Overview

When running multiple Ollama instances (e.g., across different GPUs or machines), Open WebUI can intelligently route requests to:

- **Avoid cold-start penalties** — Route to instances where the model is already loaded in VRAM
- **Balance load** — Distribute requests based on active connections or historical latency
- **Handle failures** — Automatically avoid instances with recent errors

## Default Behavior

**By default, round-robin routing is used** to maintain backward compatibility with existing behavior. This ensures no sudden changes for current users.

To enable smart routing, set the environment variable:

```bash
OLLAMA_LOADBALANCER_STRATEGY=cache_aware
```

Or change strategies at runtime via the API (see below).

## Routing Strategies

The load balancer supports multiple strategies that can be changed at runtime:

### ROUND_ROBIN (Default)
- **Best for:** Backward compatibility, predictable distribution
- **Behavior:** Simple rotation across all healthy instances
- **When to use:** When you want the existing behavior or even distribution regardless of load

### CACHE_AWARE
- **Best for:** Minimizing model load time
- **Behavior:** Prefers instances where the model is already loaded in VRAM. Falls back to least-connections for unloaded models.
- **When to use:** When you have models that take significant time to load and want to keep them hot in memory.

### LEAST_CONNECTIONS
- **Best for:** Even request distribution
- **Behavior:** Routes to the instance with the fewest active requests.
- **When to use:** When all models are similarly sized and you want balanced utilization.

### LATENCY_BASED
- **Best for:** Optimizing response time
- **Behavior:** Routes based on historical average response times, with penalties for active load.
- **When to use:** When you have heterogeneous hardware (fast vs slow GPUs) and want to prefer faster instances.

### ROUND_ROBIN
- **Best for:** Simple rotation
- **Behavior:** Simple rotation across all healthy instances.
- **When to use:** When you want predictable, even distribution regardless of load.

## API Endpoints

### Get Load Balancer Statistics

```http
GET /api/loadbalancer/stats
```

Returns current routing statistics including:
- Active requests per instance
- Historical latency averages
- Currently loaded models per instance
- Instance health status

**Example Response:**
```json
{
  "strategy": "cache_aware",
  "instances": {
    "0": {
      "url": "http://ollama-1:11434",
      "active_requests": 2,
      "total_requests": 150,
      "avg_latency_ms": 125.5,
      "is_healthy": true
    },
    "1": {
      "url": "http://ollama-2:11434",
      "active_requests": 0,
      "total_requests": 98,
      "avg_latency_ms": 89.2,
      "is_healthy": true
    }
  },
  "loaded_models": {
    "llama3.2": [
      {
        "url_idx": 0,
        "expires_in": 245.3,
        "size_vram": 5333539264
      }
    ]
  }
}
```

### Change Routing Strategy

```http
POST /api/loadbalancer/strategy
Content-Type: application/json

{
  "strategy": "least_connections"
}
```

Valid strategies: `cache_aware`, `round_robin`, `least_connections`, `latency_based`

## How It Works

1. **Model Discovery:** Open WebUI polls `/api/ps` from all configured Ollama instances to discover which models are loaded and when they expire.

2. **Request Routing:** When a request comes in:
   - The load balancer checks which instances have the requested model loaded
   - Among loaded instances, it considers active request count and expiration time
   - If no loaded instances exist, it falls back to the configured strategy

3. **Health Tracking:** Instances with recent errors enter a cooldown period (30 seconds) before receiving new requests.

4. **Metrics Collection:** Response times and active connections are tracked for latency-based routing decisions.

## Configuration

### Environment Variable

Set the default routing strategy via environment variable:

```bash
# Options: round_robin (default), cache_aware, least_connections, latency_based
OLLAMA_LOADBALANCER_STRATEGY=cache_aware
```

This is evaluated at startup. You can override it at runtime via the API.

### Multiple Ollama Instances

No additional configuration is required beyond the environment variable. The load balancer automatically uses the Ollama instances configured in Open WebUI settings.

To configure multiple Ollama instances:
1. Go to **Admin Settings** → **Connections** → **Ollama API**
2. Add multiple Ollama Base URLs
3. The load balancer will automatically distribute requests across all configured instances

## Monitoring

Monitor routing effectiveness via the stats endpoint:

```bash
curl http://your-open-webui/api/loadbalancer/stats \
  -H "Authorization: Bearer YOUR_API_KEY"
```

Key metrics to watch:
- **avg_latency_ms** — Instance performance
- **active_requests** — Current load distribution
- **loaded_models** — Cache hit potential

## Troubleshooting

### All requests going to one instance
- Check that `/api/ps` returns loaded models from all instances
- Verify all instances are healthy (not in error cooldown)
- Consider using `least_connections` strategy for more even distribution

### High latency despite cache-aware routing
- Check model expiration times — models may be unloading between requests
- Consider increasing `keep_alive` in your Ollama requests
- Use `latency_based` strategy if hardware performance varies significantly

### Instance not receiving requests
- Check `is_healthy` status in stats endpoint
- Verify the instance responds to `/api/ps`
- Check for recent errors triggering cooldown