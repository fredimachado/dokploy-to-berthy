"""Tests for dokploy-export against the fixtures in tests/fixtures.

Run from the repository root:  python -m unittest discover -s tests -v
These run the real script with --fixtures, so they never touch Docker,
Dokploy or the network.
"""

import json
import os
import re
import stat
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
EXPORT = os.path.join(ROOT, "dokploy-export")
FIXTURES = os.path.join(HERE, "fixtures")

# Every secret value in the fixtures. The fake ones share a prefix; the rest
# are listed by hand.
FAKE_PREFIX = re.compile(r"(?:ghp_|sk_live_|npm_)?fake[A-Za-z0-9_-]{6,}")
EXTRA_SECRETS = [
    "d2hhdHNhcHA6ZmFrZS1ob29rLXBhc3MtOVhxMkxtN1J0NFZ3",  # Basic auth header for WAHA
    "eyJhIjoiZTAwMzY1MWQzODQ4YzA3NTNmYzg5OTI3MjE0ZDU1MzMi",  # start of both tunnel tokens
    "ZmFrZS10dW5uZWwtc2VjcmV0",  # tunnel secret inside the token
]


def fixture_secrets(name):
    found = set(EXTRA_SECRETS)
    for dirpath, _, files in os.walk(os.path.join(FIXTURES, name)):
        for f in files:
            with open(os.path.join(dirpath, f), encoding="utf-8") as fh:
                found.update(FAKE_PREFIX.findall(fh.read()))
    # "fake" alone appears in ids such as "fake-session"; keep the long ones.
    return sorted(s for s in found if len(s) >= 12)


def run_export(fixture, project, out, *extra):
    env = dict(os.environ)
    env.pop("DOKPLOY_API_KEY", None)
    env["CLOUDFLARE_API_TOKEN"] = "fixture-token-not-used"
    return subprocess.run(
        [sys.executable, EXPORT, "--fixtures", os.path.join(FIXTURES, fixture), "--project", project, "--out", out] + list(extra),
        stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=env)


def walk(out, skip_secrets=True):
    for dirpath, dirs, files in os.walk(out):
        rel = os.path.relpath(dirpath, out)
        if skip_secrets and (rel == "secrets" or rel.startswith("secrets" + os.sep)):
            continue
        for f in files:
            yield os.path.join(dirpath, f)


def read_secrets_env(path):
    names = {}
    with open(path, "rb") as fh:
        raw = fh.read()
    assert b"\r" not in raw, "secrets.env has a CR"
    for line in raw.decode("utf-8").split("\n"):
        if not line or line.startswith("#"):
            continue
        name, sep, value = line.partition("=")
        assert sep, "line without '=': %r" % name
        names[name] = value
    return names


class ExportCase(unittest.TestCase):
    fixture = None
    project = None

    @classmethod
    def setUpClass(cls):
        if cls.fixture is None:
            raise unittest.SkipTest("base class")
        cls.tmp = tempfile.TemporaryDirectory()
        cls.out = os.path.join(cls.tmp.name, "with-secrets")
        cls.plain = os.path.join(cls.tmp.name, "no-secrets")
        cls.res = run_export(cls.fixture, cls.project, cls.out, "--include-secrets")
        cls.res_plain = run_export(cls.fixture, cls.project, cls.plain)
        if cls.res.returncode != 0 or cls.res_plain.returncode != 0:
            raise AssertionError("export failed:\n" + cls.res.stderr + cls.res_plain.stderr)
        with open(os.path.join(cls.out, "inventory.json"), encoding="utf-8") as fh:
            cls.inv = json.load(fh)
        cls.secrets = read_secrets_env(os.path.join(cls.out, "secrets", "secrets.env"))
        cls.fake = fixture_secrets(cls.fixture)

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_no_secret_value_outside_the_secrets_folder(self):
        self.assertGreater(len(self.fake), 5)
        for out in (self.out, self.plain):
            for path in walk(out):
                with open(path, encoding="utf-8") as fh:
                    text = fh.read()
                for value in self.fake:
                    self.assertNotIn(value, text, "%s leaks %s..." % (os.path.relpath(path, out), value[:10]))

    def test_no_secret_value_on_stdout_or_stderr(self):
        for res in (self.res, self.res_plain):
            for value in self.fake:
                self.assertNotIn(value, res.stdout + res.stderr)

    def test_without_the_flag_there_is_no_secrets_folder(self):
        self.assertFalse(os.path.exists(os.path.join(self.plain, "secrets")))
        with open(os.path.join(self.plain, "inventory.json"), encoding="utf-8") as fh:
            inv = json.load(fh)
        self.assertIsNone(inv["secrets"]["file"])
        self.assertEqual([n["name"] for n in inv["secrets"]["names"]], [n["name"] for n in self.inv["secrets"]["names"]])

    @unittest.skipIf(os.name == "nt", "POSIX modes only")
    def test_modes(self):
        for dirpath, dirs, files in os.walk(self.out):
            self.assertEqual(stat.S_IMODE(os.stat(dirpath).st_mode), 0o700, dirpath)
            for f in files:
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(dirpath, f)).st_mode), 0o600, f)

    def test_secrets_env_is_importable(self):
        for name, value in self.secrets.items():
            self.assertRegex(name, r"^[A-Za-z_][A-Za-z0-9_]*$")
            self.assertNotEqual(value, "", name)
            self.assertNotEqual(name, "TUNNEL_TOKEN")
            self.assertFalse(name.startswith("BERTHY_"), name)
        listed = {n["name"] for n in self.inv["secrets"]["names"] if n["importable"]}
        self.assertEqual(listed, set(self.secrets))

    def test_refuses_a_non_empty_output_folder(self):
        res = run_export(self.fixture, self.project, self.out)
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("not empty", res.stderr)

    def test_inventory_has_no_raw_env_lists(self):
        text = json.dumps(self.inv)
        self.assertNotRegex(text, r'"Env"\s*:')
        for path in walk(self.out):
            if path.endswith(".json") and os.sep + "docker" + os.sep in path:
                with open(path, encoding="utf-8") as fh:
                    for m in re.finditer(r'"([A-Za-z_][A-Za-z0-9_]*)=([^"]*)"', fh.read()):
                        self.assertIn(m.group(2), ("<redacted>", ""), m.group(1))


class BookingExport(ExportCase):
    fixture = "booking"
    project = "Booking"

    def app(self):
        return self.inv["applications"][0]

    def test_shared_secret_gets_one_name(self):
        waha = {e["name"]: e for e in self.inv["compose"][0]["env"]}
        self.assertEqual(waha["WAHA_API_KEY"]["secret_name"], "Waha__ApiKey")
        self.assertNotIn("WAHA_API_KEY", self.secrets)

    def test_schedule_secret_becomes_a_marker(self):
        cmds = [s["command"] for s in self.app()["schedules"]]
        self.assertIn('-H "X-Api-Key: <<secret:ScheduleProcess__ApiKey>>"', cmds[0])

    def test_classification(self):
        env = {e["name"]: e for e in self.app()["env"]}
        self.assertTrue(env["ConnectionStrings__Database"]["looks_secret"])
        self.assertIn("connection_string_password", env["ConnectionStrings__Database"]["flags"])
        self.assertFalse(env["AllowedHosts"]["looks_secret"])
        self.assertFalse(env["Waha__BaseUrl"]["looks_secret"])
        self.assertEqual(env["Waha__BaseUrl"]["host_refs"], ["waha"])
        hook = {e["name"]: e for e in self.inv["compose"][0]["env"]}["WHATSAPP_HOOK_URL"]
        self.assertFalse(hook["looks_secret"])
        self.assertEqual(hook["host_refs"], ["booking-api-x7k2qd"])

    def test_registry_password_is_kept_apart(self):
        self.assertEqual(self.app()["source"]["password_secret"], "GHCR_TOKEN")
        self.assertNotIn("GHCR_TOKEN", self.secrets)
        with open(os.path.join(self.out, "secrets", "registry", "GHCR_TOKEN"), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), "ghp_fakeGhcrToken0123456789abcdefABCDEF\n")

    def test_tunnel_route_resolves_to_the_host_port_owner(self):
        cf = self.inv["cloudflared"][0]
        self.assertEqual(cf["account_id"], "0123456789abcdef0123456789abcdef")
        route = cf["routes"][0]
        self.assertEqual(route["hostname"], "api.booking.example.com")
        self.assertEqual(route["target"]["owner"], "booking-api-x7k2qd")
        self.assertEqual(route["target"]["target_port"], 8080)

    def test_compose_facts(self):
        c = self.inv["compose"][0]
        self.assertEqual(c["project_name"], "booking-waha-m3p9tz")
        self.assertTrue(c["files"]["file_matches_running_containers"])
        self.assertEqual([v["key"] for v in c["volumes"]], ["sessions", "media"])
        with open(os.path.join(self.out, c["files"]["exported"][0]["file"]), encoding="utf-8") as fh:
            self.assertIn("container_name: waha", fh.read())

    def test_dokploy_facts(self):
        d = self.inv["dokploy"]
        self.assertEqual(d["version"], "v0.31.8")
        self.assertTrue(d["docker_cleanup_enabled"])
        self.assertIsNone(d["tz"])

    def test_list_projects(self):
        res = subprocess.run([sys.executable, EXPORT, "--fixtures", os.path.join(FIXTURES, "booking"), "--list"],
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(res.returncode, 0, res.stderr)
        self.assertIn("Booking", res.stdout)
        self.assertIn("Other Project", res.stdout)

    def test_unknown_project(self):
        with tempfile.TemporaryDirectory() as d:
            res = run_export("booking", "Nope", os.path.join(d, "o"))
        self.assertNotEqual(res.returncode, 0)
        self.assertIn("Booking", res.stderr)


class ShopExport(ExportCase):
    fixture = "shop"
    project = "Shop"

    def test_git_build_is_flagged(self):
        self.assertTrue(self.inv["applications"][0]["source"]["built_by_dokploy"])

    def test_tunnel_token_is_renamed(self):
        self.assertIn("DOKPLOY_TUNNEL_TOKEN", self.secrets)
        self.assertNotIn("TUNNEL_TOKEN", self.secrets)

    def test_empty_value_has_no_secret(self):
        env = {e["name"]: e for e in self.inv["applications"][0]["env"]}
        self.assertIsNone(env["EMPTY_ONE"]["secret_name"])
        self.assertIn("empty", env["EMPTY_ONE"]["flags"])

    def test_dokploy_refs_are_kept(self):
        env = {e["name"]: e for e in self.inv["applications"][0]["env"]}
        self.assertEqual(env["SENTRY_DSN"]["dokploy_refs"], ["project.SENTRY_DSN"])

    def test_database(self):
        db = self.inv["databases"][0]
        self.assertEqual(db["kind"], "postgres")
        self.assertEqual(db["volumes"][0]["docker_name"], "shop-db-x9y8z7-data")
        self.assertEqual(db["database_backups"][0]["keep_latest"], 7)
        env = {e["name"]: e for e in db["env"]}
        self.assertEqual(env["POSTGRES_PASSWORD"]["secret_name"], db["password_secrets"]["databasePassword"])

    def test_file_mount_content_goes_to_secrets(self):
        m = [m for m in self.inv["applications"][0]["mounts"] if m["type"] == "file"][0]
        self.assertNotIn("content", m)
        with open(os.path.join(self.out, m["secrets_copy"]), encoding="utf-8") as fh:
            self.assertEqual(fh.read(), '{"feature": true}')

    def test_routes_by_name(self):
        routes = self.inv["cloudflared"][0]["routes"]
        self.assertEqual(routes[0]["target"]["owner"], "shop-web-k2j4h1")
        self.assertEqual(routes[1]["target"]["owner_kind"], "database")


if __name__ == "__main__":
    unittest.main()
