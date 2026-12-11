#!/usr/bin/env python3
"""本地 mock 服务：模拟签到/余额/猫猫接口，用于端到端测试。"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

STATE = {"points": 1000, "checked": False, "cat_home": False, "cat_dispatched": False,
         "fail_collect": "--fail-collect" in sys.argv, "fail_dispatch": "--fail-dispatch" in sys.argv}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, payload, code=200):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.startswith("/api/user/points"):
            self._send({"code": 0, "data": {"points": STATE["points"]}})
        elif self.path.startswith("/api/cat/status"):
            self._send({"code": 0, "data": {"can_collect": STATE["cat_home"],
                                            "can_dispatch": not STATE["cat_dispatched"],
                                            "cat": {"status": "traveling" if STATE["cat_dispatched"] else "home"}}})
        else:
            self._send({"code": 404}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length", 0))
        self.rfile.read(length)
        if self.path.startswith("/api/checkin"):
            if not STATE["checked"]:
                STATE["checked"] = True
                STATE["points"] += 100
            self._send({"code": 0, "data": {"points": 100, "message": "ok"}})
        elif self.path.startswith("/api/cat/collect"):
            if STATE["fail_collect"]:
                self._send({"code": 500, "message": "boom"}, 500)
            else:
                STATE["points"] += 8
                STATE["cat_home"] = False
            self._send({"code": 0, "data": {"points": 8}})
        elif self.path.startswith("/api/cat/dispatch"):
            if STATE["fail_dispatch"]:
                self._send({"code": 500, "message": "boom"}, 500)
            else:
                STATE["cat_dispatched"] = True
            self._send({"code": 0, "data": {"message": "dispatched"}})
        else:
            self._send({"code": 404}, 404)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 and sys.argv[1].isdigit() else 18765
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()
