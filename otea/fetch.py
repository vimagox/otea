import json
import urllib.request

from . import __version__

USER_AGENT = f"otea/{__version__} (+https://vimagox.dev/otea/)"


def get(url, *, headers=None, data=None, timeout=30):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def get_json(url, **kwargs):
    return json.loads(get(url, **kwargs))
