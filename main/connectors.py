"""Fly's connectors. The agent calls an address inside Fly. Fly checks that this Sprite may use the connector, and
for this address, then adds the key and passes the call on. So there is no key on this Sprite, and none in this code.
"""
import json
import urllib.request

GATEWAY = "http://sprite.internal/v1/gateway/list"


def address(provider):
    """Where to call this provider, or None when there is no connector for it that we may use."""
    try:
        with urllib.request.urlopen(GATEWAY, timeout=5) as r: found = json.load(r)
    except (OSError, ValueError): return None
    return next((c["gateway_base_url"] for c in found.get("connections", []) if str(c.get("provider")).startswith(provider)), None)
