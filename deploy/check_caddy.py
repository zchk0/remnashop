"""Exercise Caddy and nginx with isolated local upstreams, without contacting the shop."""

import secrets
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NETWORK = "proxy-test-" + secrets.token_hex(5)
SERVER = """
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
import threading
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        self.end_headers()
        self.wfile.write(f"{self.server.server_port} {self.headers['Host']} {self.headers['X-Real-IP']}".encode())
for port in (5000,5001,8010):
    threading.Thread(target=ThreadingHTTPServer(('',port),Handler).serve_forever,daemon=True).start()
threading.Event().wait()
"""
CHECK = """
import httpx,time
for host in ('bot2.zchk.ru','bot2.tobevpn.help'):
    with httpx.Client(base_url='http://edge',headers={'Host':host,'X-Real-IP':'192.0.2.2'},trust_env=False) as c:
        for i in range(30):
            try:
                if c.get('/').status_code==200:
                    break
            except httpx.HTTPError:
                pass
            time.sleep(.5)
        for path,port in [('/',5000),('/dashboard',5000),('/api/v1/auth/login',5000),
                    ('/api/v1/telegram',5001),('/api/v1/remnawave',5000),('/api/config',8010)]:
            response=c.get(path)
            assert response.text.startswith(f'{port} {host} ') and not response.text.endswith('192.0.2.2'), (path,response.text)
        for path in ('/internal','/internal/test','/api/v1/auth/bootstrap','/api/v1/auth/bootstrap/'):
            assert c.post(path).status_code==404,path
        print(host,'OK')
"""


def docker(*args):
    return subprocess.check_output(["docker", *args], text=True).strip()


def check():
    ids = []
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "Caddyfile"
        path.write_text(
            (ROOT / "deploy/Caddyfile.zchk")
            .read_text()
            .replace("bot2.", "http://bot2.")
        )
        docker("network", "create", "--internal", NETWORK)

        def run(*args):
            ids.append(docker("run", "--rm", "-d", "--network", NETWORK, *args))

        try:
            run(
                "--network-alias",
                "api",
                "--network-alias",
                "telegram",
                "--network-alias",
                "tobevpn",
                "--entrypoint",
                "python",
                "rs532-api:check",
                "-c",
                SERVER,
            )
            run(
                "--network-alias",
                "remnashop-121-gateway",
                "-v",
                f"{ROOT / 'deploy/shop.conf'}:/etc/nginx/conf.d/default.conf:ro",
                "nginx:stable-alpine",
            )
            run(
                "--network-alias",
                "edge",
                "-v",
                f"{path}:/etc/caddy/Caddyfile:ro",
                "caddy:2-alpine",
            )
            print(docker("exec", ids[0], "python", "-c", CHECK))
        finally:
            if ids:
                docker("stop", "-t", "1", *ids)
            docker("network", "rm", NETWORK)


if __name__ == "__main__":
    check()
