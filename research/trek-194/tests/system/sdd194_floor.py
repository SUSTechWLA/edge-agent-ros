"""SDD-194. Declare the simulated observation boundary already enforced by the native station."""

from edge_contracts.mission_constraints import DOORWAY
from tests.system.sdd187_floor import World


class ConstraintWorld(World):
    """The graph contains door nodes only. There is no room-entry primitive."""

    def catalog(self):
        return dict(super().catalog(), inspection=DOORWAY)

    def verify(self, report):
        if not super().verify(report):
            return False
        # Native Site attaches measurements to the submitted report. Independently
        # require each inspection to retain its original reading and review flag.
        items = self.native.row["report"]["items"]
        for effect in self.receipts:
            cmd = effect["command"]
            if cmd["kind"] != "inspect":
                continue
            item = items.get(cmd["target"])
            if (not item or item["event_id"] != effect["event_id"]
                    or item["value"] != effect["value"]
                    or item["value"] not in {"clear", "unknown", "occupied", "closed"}
                    or item["review"] is not (item["value"] != "clear")):
                return False
        return True
