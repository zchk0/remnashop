from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        self.rfile.read(int(self.headers.get("Content-Length", "0")))
        method = self.path.split("/")[-1].lower()
        answer = {
            "getme": dict(
                id=12345678,
                first_name="Test",
                username="rs555_test_bot",
                is_bot=True,
                can_join_groups=False,
                can_read_all_group_messages=False,
                supports_inline_queries=False,
            ),
            "getwebhookinfo": dict(
                url="https://bot2.tobevpn.help/api/v1/telegram",
                has_custom_certificate=False,
                pending_update_count=0,
            ),
            "getmycommands": [],
        }.get(method, True)
        if method in ("getme", "setwebhook", "getwebhookinfo"):
            print(method, flush=True)
        body = json.dumps(dict(ok=True, result=answer)).encode()
        self.send_response(200)
        self.send_header("Content-type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


ThreadingHTTPServer(("", 8088), Handler).serve_forever()
