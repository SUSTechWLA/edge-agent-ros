from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from exploration.scan_store import ScanStore


class ScanStoreTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "scans.db"
        self.db = ScanStore(self.path)
        self.start = self.cmd("start")
        self.db.transition("custom","STARTING","OPEN",epoch_ns="100",frame="map",source_node="/mapper",
                           map_source="gid-map",pose_source="gid-pose",clock_domain="system",calibration_id="verified")

    def cmd(self, action, op=None):
        return self.db.command(dict(action=action,operation_id=op or action,scan_id="custom"))

    @staticmethod
    def frame(stamp, x=0, cells=None):
        return dict(stamp=stamp,ros_now_ns=stamp,pose_header_ns=stamp,map_header_ns=stamp,pose_stamp_ns=stamp,map_epoch_ns=100,
            map_source="gid-map",pose_source="gid-pose",map_owner="/mapper",pose_owner="/mapper",clock_domain="system",
            pose=dict(x=x,y=0.,yaw=0.,frame="map"),grid=dict(width=2,height=2,resolution=.1,frame="map",
            origin=[x,0.,0.],cells=[0,100,-1,0] if cells is None else cells))

    def test_user_end_only_seals_all_tiles_and_idempotent_commands_survive_restart(self):
        self.db.integrate("custom",self.frame(200))
        self.db.integrate("custom",self.frame(300,-1000.))
        self.db.integrate("custom",self.frame(400,1000.))
        self.db=ScanStore(self.path)
        self.assertEqual(self.cmd("start"),self.start)
        self.assertEqual(self.db.current()["state"],"OPEN")
        first=self.db.read("custom",tile=(0,0))
        self.assertEqual(first["grid"]["cells"][:2],[0,100])
        self.assertEqual(first["epoch_ns"],"100")
        overview=self.db.read("custom",overview=True)
        self.assertEqual(sum(p[2] for p in overview["bins"]),9)
        self.assertGreater(overview["tile_stride"],1)
        end=self.cmd("end")
        self.assertEqual(self.cmd("end"),end)
        self.assertIsNone(self.db.current())
        self.assertFalse(self.db.integrate("custom",self.frame(500)))
        self.assertEqual(self.db.metadata("custom")["scan_ref"],end["scan_ref"])
        self.assertEqual(self.db.navigation_window("custom",self.frame(0)["grid"])[0]["cells"],[0,100,-1,0])
        with self.assertRaisesRegex(ValueError,"conflict"):
            self.cmd("resume","end")

    def test_pause_baseline_prevents_backfill_from_the_shared_live_window(self):
        self.db.integrate("custom",self.frame(200,cells=[0,-1,-1,-1]))
        self.cmd("pause")
        self.assertFalse(self.db.integrate("custom",self.frame(300)))
        self.cmd("resume")
        self.db.integrate("custom",self.frame(400))
        self.assertEqual(self.db.read("custom",tile=(0,0))["grid"]["cells"][:2],[0,-1])
        self.db.integrate("custom",self.frame(500,cells=[0,0,-1,0]))
        self.assertEqual(self.db.read("custom",tile=(0,0))["grid"]["cells"][:2],[0,0])
        self.db.integrate("custom",self.frame(600))
        self.assertEqual(self.db.read("custom",tile=(0,0))["grid"]["cells"][:2],[0,100])

    def test_source_drift_capacity_and_stamp_conflict_leave_previous_revision_intact(self):
        self.db.max_tiles=1
        snap=self.frame(200)
        self.db.integrate("custom",snap)
        bad=[
            self.frame(200,cells=[0,0,0,0]), self.frame(300,400.),
            {**self.frame(300),"map_epoch_ns":101}, {**self.frame(300),"pose_source":"unregistered"},
            {**self.frame(300),"clock_domain":"other"}, self.frame(300,.055),
        ]
        for frame in bad:
            with self.assertRaises(ValueError):
                self.db.integrate("custom",frame)
        self.assertEqual(self.db.current()["revision"],1)
        self.assertEqual(self.db.current()["tile_count"],1)
        self.assertFalse(self.db.integrate("custom",deepcopy(snap)))
        self.assertEqual(self.db.read("custom")["session"]["measured_trail"],[["200",0,0.]])
        with self.assertRaisesRegex(ValueError,"active"):
            self.db.command(dict(action="start",scan_id="different",operation_id="other"))


if __name__ == "__main__":
    unittest.main()
