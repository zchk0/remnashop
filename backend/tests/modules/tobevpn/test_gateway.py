import re
from pathlib import Path

from fastapi import FastAPI
from starlette.routing import Match

from app.modules.tobevpn.api.errors import DeviceRoute

CONFIG = Path(__file__).resolve().parents[4] / "deploy" / "shop.conf"


def test_switched_operations_are_served_here(api_app: FastAPI):
    block = re.search(
        r'map "\$request_method \$uri" \$devices \{(.*?)\n\}', CONFIG.read_text(), re.S
    )
    assert block
    lines = [line.strip() for line in block[1].splitlines() if line.strip()]
    assert lines.pop(0) == "default http://tobevpn:8010;"
    for line in lines:
        entry = re.fullmatch(r'"(~\^)?([A-Z]+) (/api/\S+?)(\$)?" http://api:5000;', line)
        assert entry, f"Unexpected switch: {line}"
        method, path = entry[2], entry[3]
        # a pattern is anchored on both sides, so it can't take a neighbouring path along
        assert bool(entry[1]) == bool(entry[4]) == ("[" in path), f"Unexpected switch: {line}"
        path = path.replace("[^/]+", "1")
        assert not set(path) & set("[]^+*\\"), f"Unexpected switch: {line}"
        scope = {"type": "http", "method": method, "path": path, "headers": []}
        route = next(r for r in api_app.routes if r.matches(scope)[0] == Match.FULL)
        assert isinstance(route, DeviceRoute), f"{method} {path} isn't a native device route"
