"""
Security & Performance Helpers for VeloHoster
==============================================
Provides:
  - In-Memory & Redis Rate Limiting protection for sensitive endpoints (login, register, whois).
  - Security headers injector middleware.
  - SQL query / connection optimization hooks.
"""
import ipaddress
from functools import wraps
from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse, JsonResponse


def get_client_ip(request):
    """Use forwarded client IPs only when REMOTE_ADDR is a trusted proxy."""
    remote_addr = request.META.get('REMOTE_ADDR', '127.0.0.1')
    try:
        remote = ipaddress.ip_address(remote_addr)
    except ValueError:
        return '127.0.0.1'

    trusted_networks = []
    for value in getattr(settings, 'TRUSTED_PROXY_IPS', []):
        try:
            trusted_networks.append(ipaddress.ip_network(value, strict=False))
        except ValueError:
            continue

    def is_trusted(address):
        return any(address in network for network in trusted_networks)

    if not is_trusted(remote):
        return str(remote)

    forwarded = request.META.get('HTTP_X_FORWARDED_FOR', '')
    chain = []
    for value in forwarded.split(','):
        try:
            chain.append(ipaddress.ip_address(value.strip()))
        except ValueError:
            continue
    chain.append(remote)

    # Walk from the app-facing proxy outward, skipping trusted proxy hops.
    for address in reversed(chain):
        if not is_trusted(address):
            return str(address)
    return str(chain[0])


def rate_limit(key_prefix='rate_limit', max_requests=60, window_seconds=60):
    """
    High-speed distributed rate limiter using Django's cache backend (Redis / LocMem).
    Protects login, register, and WHOIS search from bot spam / brute-force.
    """
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            ip = get_client_ip(request)
            cache_key = f"rl:{key_prefix}:{ip}"
            
            try:
                # add + incr are atomic cache operations; get/set can lose
                # increments when concurrent requests hit a new key.
                cache.add(cache_key, 0, timeout=window_seconds)
                current_count = cache.incr(cache_key)
                if current_count > max_requests:
                    if request.headers.get('x-requested-with') == 'XMLHttpRequest' or request.path.startswith('/api/'):
                        return JsonResponse({
                            'error': 'Too Many Requests',
                            'message': 'Rate limit exceeded. Please wait a moment before trying again.',
                        }, status=429)
                    return HttpResponse('Too many requests. Please slow down and try again in a few moments.', status=429)
                
            except Exception:
                # If cache is temporarily unavailable, don't block user traffic
                pass
            
            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator

