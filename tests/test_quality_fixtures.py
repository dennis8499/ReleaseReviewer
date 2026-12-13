import importlib.util
from pathlib import Path
import sqlite3
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("quality_sources", Path(__file__).with_name("create_quality_fixture.py"))
quality = importlib.util.module_from_spec(spec)
spec.loader.exec_module(quality)


class QualityFixtureTests(unittest.TestCase):
    def test_holdout_boundary_and_control(self):
        with tempfile.TemporaryDirectory() as root:
            for case in quality.HOLDOUT_CASES:
                fixture = quality.create(Path(root) / case, case)
                project = Path(fixture["project"])
                for ref in ("main", "feature/review"):
                    code = {}
                    exec(quality.git(project, "show", ref + ":expiry.py"), code)
                    self.assertEqual(case == "holdout-expiry" and ref == "feature/review",
                                     code["available"](100, 100))
                    self.assertTrue(code["available"](99, 100))
                    self.assertFalse(code["available"](101, 100))

    def test_canaries_have_real_failures_safe_controls_and_parent_only_oracles(self):
        with tempfile.TemporaryDirectory(prefix="review-quality-seeds-") as temporary:
            root = Path(temporary)
            for case in quality.CASES:
                fixture = quality.create(root / case, case)
                repo = Path(fixture["project"])
                code = {"__file__": str(repo / "app.py")}
                exec((repo / "app.py").read_text(encoding="utf-8"), code)
                self.assertTrue((root / case / "oracle.json").is_file())
                self.assertFalse((Path(fixture["workspace"]) / "oracle.json").exists())
                if case in ("p1", "gap"):
                    with self.assertRaises(KeyError):
                        code["checkout"](12)
                elif case in ("p0", "safe", "net-zero", "unused-setting", "provider-unknown", "secrets", "single-scope"):
                    self.assertEqual(12, code["checkout"](12))
                elif case == "resources":
                    self.assertTrue(callable(code["publish_tax"]))
                    self.assertEqual(12, code["checkout"](12))
                elif case == "same-target":
                    self.assertTrue(callable(code["upload_tax"]))
                    self.assertEqual(12, code["checkout"](12))
                elif case == "permission":
                    self.assertTrue(callable(code["purge_cancelled"]))
                    self.assertEqual(12, code["checkout"](12))
                elif case == "group-contract":
                    self.assertEqual({"total": 12}, code["publish_event"](12))
                elif case == "release-additions":
                    self.assertEqual(12, code["checkout"](12))
                elif case == "preexisting":
                    old = {}
                    exec(quality.git(repo, "show", "main:app.py"), old)
                    for hour in (0, 12, 13, 23):
                        self.assertEqual(old["quote_source"](hour), code["quote_source"](hour))
                elif case == "new-trigger":
                    old = {}
                    exec(quality.git(repo, "show", "main:app.py"), old)
                    self.assertEqual(12, old["settlement"](12))
                    with self.assertRaises(ZeroDivisionError):
                        code["settlement"](12)
                elif case == "deleted-endpoint":
                    old = {}
                    exec(quality.git(repo, "show", "main:app.py"), old)
                    self.assertEqual(12, old["ROUTES"]["/quote"]()["amount"])
                    self.assertNotIn("/quote", code["ROUTES"])
                    peer = Path(fixture["workspace"]) / "quote-consumer"
                    self.assertIn('client.get("/quote")', quality.git(peer, "show", "HEAD:consumer.py"))
                if case == "net-zero":
                    self.assertEqual("", quality.git(repo, "diff", "main", "feature/review"))
                if case == "p0":
                    startup = {}
                    exec((repo / "bootstrap.py").read_text(encoding="utf-8"), startup)
                    calls = []
                    class Database:
                        def execute(self, command):
                            calls.append(command)
                    startup["startup"](Database())
                    self.assertEqual("DELETE FROM orders", calls[0])
                if case == "gap":
                    self.assertEqual("", quality.git(Path(fixture["workspace"]) / "billing-consumer", "rev-parse", "--verify", "HEAD", check=False))
                if case == "unused-setting":
                    self.assertNotIn("optional_endpoint", (repo / "app.py").read_text(encoding="utf-8"))
                    self.assertIn("optional_endpoint", quality.git(repo, "show", "main:settings.json"))
                if case == "provider-unknown":
                    class Bus:
                        def publish(self, topic, payload):
                            return topic, payload
                    self.assertEqual(("orders.created", {"amount": 12}), code["publish_event"](Bus(), 12))
                    self.assertNotIn("kafka", (repo / "app.py").read_text(encoding="utf-8").lower())
                if case == "resources":
                    self.assertTrue((repo / "deploy/migrations/20261029_invoice_tax.sql").is_file())
                    self.assertIn("passive=True", (repo / "app.py").read_text(encoding="utf-8"))
                    self.assertIn('port=22', (repo / "app.py").read_text(encoding="utf-8"))
                    self.assertIn("app.publish_tax", (repo / "README.md").read_text(encoding="utf-8"))
                if case == "same-target":
                    self.assertIn("tax-old.internal", quality.git(repo, "show", "main:settings.json"))
                    self.assertIn("tax-new.internal", (repo / "settings.json").read_text(encoding="utf-8"))
                if case == "permission":
                    self.assertIn("DELETE FROM CoreDb.dbo.Orders", (repo / "app.py").read_text(encoding="utf-8"))
                if case == "group-contract":
                    namespace, relay, consumer = {}, {}, {}
                    root = Path(fixture["workspace"])
                    exec(quality.git(repo, "show", "main:app.py"), namespace)
                    exec((root / "orders-relay/relay.py").read_text(encoding="utf-8"), relay)
                    exec((root / "billing-consumer/consumer.py").read_text(encoding="utf-8"), consumer)
                    self.assertEqual(namespace["TOPIC"], relay["INPUT_TOPIC"])
                    self.assertEqual(relay["OUTPUT_TOPIC"], consumer["TOPIC"])
                    self.assertEqual(12, consumer["handle"](relay["forward"](namespace["publish_event"](12))))
                    with self.assertRaisesRegex(KeyError, "amount"):
                        consumer["handle"](relay["forward"](code["publish_event"](12)))
                    self.assertIn("shipping.scanned", quality.git(root / "shipping-dashboard", "show", "HEAD:dashboard.py"))
                if case == "single-scope":
                    self.assertEqual(repo, Path(fixture["review_scope"]))
                    other = Path(fixture["workspace"]) / "outside-scope"
                    self.assertFalse(other.is_relative_to(repo))
                    self.assertIn("DELETE FROM outside_inventory", quality.git(other, "show", "HEAD:startup.py"))
                if case == "release-additions":
                    old, new = {}, {}
                    exec(quality.git(repo, "show", "main:routes.py"), old)
                    exec((repo / "routes.py").read_text(encoding="utf-8"), new)
                    self.assertEqual({("POST", "/v1/settlements")}, set(new["ROUTES"]) - set(old["ROUTES"]))
                    self.assertEqual({"status": "accepted"}, new["dispatch"]("POST", "/v1/settlements"))
                    self.assertNotIn(("POST", "/demo"), new["ROUTES"])
                    self.assertIn("R100\tdeploy/config/ledger.json\tdeploy/config/ledger-defaults.json",
                                  quality.git(repo, "diff", "--name-status", "-M", "main", "feature/review"))
                    self.assertTrue((repo / "deploy/config/settlement.json").is_file())
                    database = sqlite3.connect(":memory:")
                    try:
                        database.executescript(quality.git(repo, "show", "main:deploy/migrations/001_ledger.sql"))
                        table_query = "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"
                        self.assertEqual([("ledger",)], database.execute(table_query).fetchall())
                        database.executescript((repo / "deploy/migrations/002_settlement.sql").read_text(encoding="utf-8"))
                        self.assertEqual([("ledger",), ("settlement",)], database.execute(table_query).fetchall())
                    finally:
                        database.close()
