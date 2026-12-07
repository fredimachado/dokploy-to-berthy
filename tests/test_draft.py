"""Tests for dokploy-draft: export each fixture, draft it, check the result.

Run from the repository root:  python -m unittest discover -s tests -v
`berthy config validate` runs when a berthy CLI is on PATH.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest

from test_export import FIXTURES, fixture_secrets, read_secrets_env, run_export

HERE = os.path.dirname(os.path.abspath(__file__))
DRAFT = os.path.join(os.path.dirname(HERE), "dokploy-draft")

try:
    import yaml  # type: ignore
except ImportError:
    yaml = None


def run_draft(export_dir, out, *extra):
    return subprocess.run([sys.executable, DRAFT, export_dir, "--out", out] + list(extra),
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True)


def validate(manifest_dir, tmp):
    env = dict(os.environ)
    env["BERTHY_CONFIG"] = os.path.join(tmp, "berthy-config.json")
    return subprocess.run(["berthy", "config", "validate", "-e", "prod", "--manifest-dir", manifest_dir],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, universal_newlines=True, env=env)


class DraftCase(unittest.TestCase):
    fixture = None
    project = None

    @classmethod
    def setUpClass(cls):
        if cls.fixture is None:
            raise unittest.SkipTest("base class")
        cls.tmp = tempfile.TemporaryDirectory()
        exp = os.path.join(cls.tmp.name, "export")
        res = run_export(cls.fixture, cls.project, exp, "--include-secrets")
        if res.returncode != 0:
            raise AssertionError(res.stderr)
        cls.out = os.path.join(cls.tmp.name, "draft")
        cls.res = run_draft(exp, cls.out)
        if cls.res.returncode != 0:
            raise AssertionError(cls.res.stderr)
        cls.out_noyaml = os.path.join(cls.tmp.name, "draft-noyaml")
        res = run_draft(exp, cls.out_noyaml, "--no-yaml")
        if res.returncode != 0:
            raise AssertionError(res.stderr)
        cls.fake = fixture_secrets(cls.fixture)
        with open(os.path.join(cls.out, ".berthy", "berthy.yml"), encoding="utf-8") as f:
            cls.text = f.read()
        cls.manifest = yaml.safe_load(cls.text) if yaml else None
        with open(os.path.join(cls.out, "berthy-secrets.env"), encoding="utf-8") as f:
            cls.secrets = dict(l.split("=", 1) for l in f.read().splitlines() if l and not l.startswith("#"))

    @classmethod
    def tearDownClass(cls):
        cls.tmp.cleanup()

    def test_no_secret_value_in_the_manifest_or_notes(self):
        for out in (self.out, self.out_noyaml):
            for dirpath, _, files in os.walk(out):
                for f in files:
                    if f == "berthy-secrets.env":
                        continue
                    with open(os.path.join(dirpath, f), encoding="utf-8") as fh:
                        text = fh.read()
                    for v in self.fake:
                        self.assertNotIn(v, text, "%s leaks %s..." % (f, v[:10]))
        for v in self.fake:
            self.assertNotIn(v, self.res.stdout + self.res.stderr)

    @unittest.skipIf(os.name == "nt", "POSIX modes only")
    def test_secrets_file_is_private(self):
        self.assertEqual(stat.S_IMODE(os.stat(os.path.join(self.out, "berthy-secrets.env")).st_mode), 0o600)

    def test_secrets_file_has_every_secret_the_manifest_reads(self):
        if self.manifest is None:
            self.skipTest("PyYAML is not installed")
        wanted = set()
        for app in self.manifest["apps"].values():
            for item in (app.get("env") or {}).get("secret") or []:
                wanted.add(item if isinstance(item, str) else list(item.values())[0])
            for v in ((app.get("env") or {}).get("template") or {}).values():
                wanted.update(__import__("re").findall(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}", v))
        for d in (self.manifest.get("destinations") or {}).values():
            wanted.update([d["access_key_secret"], d["secret_key_secret"]])
        self.assertEqual(wanted, set(self.secrets))

    @unittest.skipIf(shutil.which("berthy") is None, "no berthy CLI on PATH")
    def test_berthy_validates_both_drafts(self):
        for out in (self.out, self.out_noyaml):
            res = validate(os.path.join(out, ".berthy"), self.tmp.name)
            self.assertEqual(res.returncode, 0, res.stdout + res.stderr)
            self.assertIn("manifest valid", res.stdout + res.stderr)


class BookingDraft(DraftCase):
    fixture = "booking"
    project = "Booking"

    def test_names_and_aliases(self):
        if self.manifest is None:
            self.skipTest("PyYAML is not installed")
        m = self.manifest
        self.assertEqual(m["project"], "booking")
        self.assertEqual(list(m["apps"]), ["waha", "api"])
        api = m["apps"]["api"]
        self.assertEqual(api["image"], "ghcr.io/acme/booking-api")
        self.assertEqual(api["depends_on"], ["waha"])
        self.assertEqual(api["env"]["plain"]["AllowedHosts"], "api.booking.example.com;localhost;127.0.0.1;api-web")
        self.assertEqual(m["apps"]["waha"]["env"]["plain"]["WHATSAPP_HOOK_URL"], "http://api-web:8080/admin/whatsapp-webhook")
        self.assertIn({"WAHA_API_KEY": "Waha__ApiKey"}, m["apps"]["waha"]["env"]["secret"])
        self.assertEqual(api["roles"]["web"]["volumes"], ["logs:/app/.logs"])
        self.assertEqual(api["roles"]["web"]["hostnames"], ["api.booking.example.com"])

    def test_r2_destination_uses_region_auto(self):
        # Dokploy keeps the bucket's location hint ("OC") as the region. R2's S3 API takes "auto".
        if self.manifest is None:
            self.skipTest("PyYAML is not installed")
        (dest,) = self.manifest["destinations"].values()
        self.assertTrue(dest["endpoint"].endswith(".r2.cloudflarestorage.com"), dest)
        self.assertEqual(dest["region"], "auto")

    def test_job_runs_against_the_alias_with_the_env_secret(self):
        if self.manifest is None:
            self.skipTest("PyYAML is not installed")
        job = self.manifest["jobs"]["run-schedule-process"]
        self.assertEqual(job["command"], ["bash", "-c",
                                          'curl -X POST http://api-web:8080/admin/run-schedule-process -H "X-Api-Key: $ScheduleProcess__ApiKey"'])

    def test_template_holds_the_password_reference(self):
        if self.manifest is None:
            self.skipTest("PyYAML is not installed")
        t = self.manifest["apps"]["api"]["env"]["template"]["ConnectionStrings__Database"]
        self.assertTrue(t.endswith("Password=${CONNECTIONSTRINGS__DATABASE_PASSWORD}"), t)
        self.assertEqual(self.secrets["CONNECTIONSTRINGS__DATABASE_PASSWORD"], "fake-db-pw-Hx83kQ2m")

    def test_compose_file(self):
        if yaml is None:
            self.skipTest("PyYAML is not installed")
        for out in (self.out, self.out_noyaml):
            with open(os.path.join(out, ".berthy", "waha.yml"), encoding="utf-8") as f:
                c = yaml.safe_load(f)
            s = c["services"]["waha"]
            for gone in ("container_name", "ports", "labels"):
                self.assertNotIn(gone, s)
            self.assertEqual(s["networks"], {"berthy": {"aliases": ["waha"]}})
            self.assertEqual(c["networks"], {"berthy": {"external": True, "name": "${BERTHY_NETWORK}"}})
            self.assertEqual(s["logging"]["driver"], "json-file")
            self.assertEqual(set(c["volumes"]), {"sessions", "media"})

    def test_cutover_todos(self):
        with open(os.path.join(self.out, "MIGRATION.md"), encoding="utf-8") as f:
            md = f.read()
        for text in ("--allow-recreate", "Docker cleanup", "never Stop or Delete", "--replace-existing", "does not carry over"):
            self.assertIn(text, md)


class ShopDraft(DraftCase):
    fixture = "shop"
    project = "Shop"

    def test_database_becomes_a_compose_app_on_the_old_volume(self):
        if yaml is None:
            self.skipTest("PyYAML is not installed")
        with open(os.path.join(self.out, ".berthy", "db.yml"), encoding="utf-8") as f:
            c = yaml.safe_load(f)
        self.assertEqual(c["volumes"]["data"], {"external": True, "name": "shop-db-x9y8z7-data"})
        self.assertEqual(self.manifest["apps"]["web"]["env"]["template"]["DATABASE_URL"],
                         "postgresql://shop:${DB_DATABASE_PASSWORD}@db:5432/shop")
        self.assertEqual(self.manifest["backups"]["db-dump"]["retention"], {"keep": 7})
        self.assertEqual(c["services"]["postgres"]["networks"], {"kedgr": {"aliases": ["db"]}})
        self.assertEqual(c["networks"], {"kedgr": {"external": True, "name": "${KEDGR_NETWORK}"}})

    def test_connector_app_is_not_drafted(self):
        if self.manifest is None:
            self.skipTest("PyYAML is not installed")
        self.assertNotIn("tunnel", self.manifest["apps"])
        self.assertNotIn("DOKPLOY_TUNNEL_TOKEN", self.secrets)

    def test_blockers(self):
        self.assertIn("3 blocker(s)", self.res.stdout)


class ReservedPrefix(unittest.TestCase):
    def test_kedgr_prefix_is_rewritten_and_reported(self):
        with tempfile.TemporaryDirectory() as tmp:
            shop = os.path.join(tmp, "shop")
            shutil.copytree(os.path.join(FIXTURES, "shop"), shop)
            app = os.path.join(shop, "api", "application.one__applicationId=app-shop-web.json")
            with open(app, encoding="utf-8") as f:
                data = json.load(f)
            data["env"] = data["env"] + "\nKEDGR_MODE=fast"
            with open(app, "w", encoding="utf-8") as f:
                json.dump(data, f)
            exp = os.path.join(tmp, "export")
            res = run_export(shop, "Shop", exp, "--include-secrets")
            self.assertEqual(res.returncode, 0, res.stderr)
            secrets = read_secrets_env(os.path.join(exp, "secrets", "secrets.env"))
            self.assertIn("DOKPLOY_KEDGR_MODE", secrets)
            for name in secrets:
                self.assertFalse(name.startswith("KEDGR_"), name)
            out = os.path.join(tmp, "draft")
            res = run_draft(exp, out)
            self.assertEqual(res.returncode, 0, res.stderr)
            with open(os.path.join(out, "MIGRATION.md"), encoding="utf-8") as f:
                md = f.read()
            self.assertIn("env KEDGR_MODE is reserved in Kedgr", md)


if __name__ == "__main__":
    unittest.main()
