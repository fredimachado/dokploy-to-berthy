"""dokploy-export's HTTP client against a local fake of the Dokploy API."""

import http.server
import importlib.machinery
import importlib.util
import json
import os
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
loader = importlib.machinery.SourceFileLoader("dokploy_export", os.path.join(os.path.dirname(HERE), "dokploy-export"))
spec = importlib.util.spec_from_loader("dokploy_export", loader)
m = importlib.util.module_from_spec(spec)
loader.exec_module(m)


class Fake(http.server.BaseHTTPRequestHandler):
    seen = []
    limited = [0]

    def log_message(self, *a):
        pass

    def do_GET(self):
        Fake.seen.append((self.command, self.path, self.headers.get("x-api-key")))
        if self.headers.get("x-api-key") != "k-123":
            return self.reply(401, {"message": "Unauthorized"})
        if self.path.startswith("/api/application.one?applicationId=missing"):
            return self.reply(404, {"message": "not found"})
        if self.path == "/api/project.all" and Fake.limited[0] < 2:
            Fake.limited[0] += 1
            return self.reply(429, {"message": "slow down"}, {"Retry-After": "0"})
        if self.path == "/api/project.all":
            return self.reply(200, [{"projectId": "p1"}])
        if self.path == "/api/schedule.list?id=a+b&scheduleType=application":
            return self.reply(200, [])
        return self.reply(500, {})

    def reply(self, code, body, headers=None):
        data = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("content-type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class HttpApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = http.server.HTTPServer(("127.0.0.1", 0), Fake)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = "http://127.0.0.1:%d/" % cls.server.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join()

    def test_get_retries_after_429(self):
        api = m.HttpApi(self.url, "k-123")
        self.assertEqual(api.get("project.all"), [{"projectId": "p1"}])
        self.assertEqual(Fake.limited[0], 2)
        self.assertTrue(all(s[0] == "GET" for s in Fake.seen))

    def test_query_parameters(self):
        api = m.HttpApi(self.url, "k-123")
        self.assertEqual(api.get("schedule.list", scheduleType="application", id="a b"), [])

    def test_not_found(self):
        with self.assertRaises(m.NotFound):
            m.HttpApi(self.url, "k-123").get("application.one", applicationId="missing")

    def test_bad_key(self):
        with self.assertRaises(m.Fatal) as ctx:
            m.HttpApi(self.url, "wrong").get("project.all")
        self.assertIn("401", str(ctx.exception))
        self.assertNotIn("wrong", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
