"""SDD-199 AC-RL. No live site credentials, registry, or simulator required."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest

from scripts.sdd199_experiment_release import ExperimentPlans, Release, digest, encode


class ExperimentReleaseTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.request = dict(run="k73-release-a", budget=500)
        self.old = self.build("3.15.217")
        self.new = self.build("3.15.801")
        self.active = [self.old]

    def build(self, version):
        root = self.root / version
        root.mkdir()
        tree = root / "tree"
        tree.mkdir()
        (tree / "source").write_text(version)
        (root / "test").write_bytes(b"pass")
        (root / "bridge.so").write_bytes(version.encode())
        (root / "sources.sha256").write_bytes(version.encode())
        source = dict(tree=str(tree), provider=version, bridge=str(root/"bridge.so"),
                      image="sim", tree_sha256=digest(version.encode()),
                      bridge_sha256=digest(version.encode()), launcher_sha256="owner")
        (root / "identity.json").write_bytes(encode(source))
        receipt = dict(passed=True, eligible_for_promotion=False, real_dispatches=0,
                       full_park=None, version=version, build=root.name,
                       identity=digest(encode(source)), tree=source["tree_sha256"],
                       bridge_sha256=source["bridge_sha256"], evidence={"test":digest(b"pass")})
        (root / "accept.json").write_bytes(encode(receipt))
        return Release(root, root/"accept.json", digest(encode(receipt)), version)

    def planner(self):
        def verify(claim):
            plan = claim["plan"]
            if digest((Path(plan["tree"])/"source").read_bytes()) != plan["tree_sha256"]:
                raise SystemExit("changed source")
        api = dict(provider=lambda tree: tree.parent.name, sim=SimpleNamespace(IMAGE="sim"), verify=verify)
        def plan(req, identity):
            return dict(req, tree=identity["tree"], bridge=identity["bridge"],
                        bridge_sha256=identity["bridge_sha256"], binds={"edge":{"/bridge.so":identity["bridge"]}},
                        env={"edge":{"SDD198_DIAGNOSTIC_ONLY":"1","SDD199_MISSION_RESILIENCE":"1"}},
                        cohort="diagnostic", eligible_for_promotion=False, heldout=False)
        return ExperimentPlans(self.root/"claims", lambda: self.active, api, plan)

    def test_refresh_drain_restart_and_rollback(self):
        planner = self.planner()
        a = planner.resolve(self.request, bind=True)
        self.active.insert(0,self.new)
        other = dict(self.request, run="k73-release-b")
        b = planner.resolve(other, bind=True)
        self.assertEqual((a["provider"],b["provider"]), (self.old.version,self.new.version))
        (self.new.build/"draining").touch()
        self.assertEqual(self.planner().verify(other,b), b)
        self.assertEqual(planner.resolve(self.request,bind=True), a)
        c = planner.resolve(dict(self.request,run="k73-release-c"))
        self.assertEqual(c["provider"], self.old.version)
        self.assertEqual(c["skipped_builds"], [[self.new.version, "draining"]])
        self.assertFalse((self.root/"claims/k73-release-c.json").exists())
        with self.assertRaises(ValueError):
            planner.verify(other, dict(b, bridge=a["bridge"]))
        with self.assertRaises(ValueError):
            planner.resolve(dict(self.request,budget=900), bind=True)

    def test_evidence_drift_never_rebinds(self):
        self.active.insert(0,self.new)
        planner = self.planner()
        planner.resolve(self.request,bind=True)
        for name in ("test","identity.json","accept.json","bridge.so","sources.sha256","tree/source"):
            with self.subTest(name=name):
                path = self.new.build/name
                before = path.read_bytes()
                path.write_bytes(b"changed")
                with self.assertRaises(ValueError):
                    planner.resolve(self.request,bind=True)
                result = planner.resolve(dict(self.request,run="k73-release-other"))
                self.assertEqual(result["provider"], self.old.version)
                path.write_bytes(before)
        self.new.receipt.unlink()
        self.old.receipt.unlink()
        with self.assertRaisesRegex(ValueError,"no verified"):
            planner.resolve(dict(self.request,run="k73-release-other"),bind=True)
        self.assertFalse((self.root/"claims/k73-release-other.json").exists())

    def test_concurrent_registration_and_tamper(self):
        def bind(_):
            return self.planner().resolve(self.request,bind=True)
        with ThreadPoolExecutor(4) as pool:
            plans = list(pool.map(bind, range(12)))
        self.assertEqual(plans,[plans[0]]*12)
        records = list((self.root/"claims").iterdir())
        self.assertEqual(len(records),1)
        records[0].write_bytes(b"{}")
        with self.assertRaises(ValueError):
            bind(1)
        self.assertEqual(records[0].read_bytes(), b"{}")

    def test_missing_and_conflicting_providers(self):
        planner = self.planner()
        for entries in ([],[self.old,self.old]):
            self.active[:] = entries
            with self.assertRaises(ValueError):
                planner.resolve(self.request, bind=True)
        self.assertFalse((self.root/"claims").exists())
        with self.assertRaises(ValueError):
            planner.resolve(dict(self.request,run="../unknown"),bind=True)


if __name__ == "__main__":
    unittest.main()
