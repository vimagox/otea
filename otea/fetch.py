import json
import ssl
import urllib.request

import certifi

from . import __version__

# Some public APIs (Legistar among them) refuse a user agent that holds a URL.
USER_AGENT = f"otea/{__version__} (vimagox.dev/otea)"
# certifi's roots, since the ones bundled with some Python builds miss newer authorities.
TLS = ssl.create_default_context(cafile=certifi.where())


def get(url, *, headers=None, data=None, timeout=30):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout, context=TLS) as resp:
        return resp.read()


def get_json(url, **kwargs):
    return json.loads(get(url, **kwargs))
