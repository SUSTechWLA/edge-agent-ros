"""SDD-177. A simulated station separate from the retrieval provider and scorer."""
from edge_contracts.patrol_work_order import create_work_order
from navigation.patrol_work_order_runner import PatrolWorkOrderLedger, PatrolWorkOrderRunner

from .sources import require


class DiscreteSite:
    """Only demonstrated directed edges. Station coordinates encode IDs, not scene geometry."""

    def __init__(self, start, edges, revision):
        self.visits = [start]
        self.edges = edges
        self.revision = revision
        self.receipts = {}
        self.poses = {}
        self.dispatches = []
        self.queries = []
        self.ns = 1_000_000_000

    def read_station_clock(self):
        return dict(clock_id="sim", source_id="node", stamp_ns=self.ns)

    def read_station_observation(self, operation_id):
        return self.poses.get(operation_id)

    def read_energy_and_bays(self):
        return dict(soc_pct=101 - len(self.visits))

    def read_active_map_revision(self):
        return self.revision

    def query_operation(self, operation_id):
        self.queries.append(operation_id)
        return self.receipts.get(operation_id, dict(found=False))

    def dispatch_station(self, operation_id, station, map_revision):
        self.dispatches.append(operation_id)
        if operation_id in self.receipts:
            return self.receipts[operation_id]
        point = int(station["station_id"])
        require(map_revision == self.revision and (self.visits[-1], point) in self.edges, "invalid edge")
        self.visits.append(point)
        self.ns += 1_000_000_000
        binding = dict(clock_id="sim", operation_id=operation_id, station_id=str(point), map_revision=map_revision)
        receipt = dict(**binding, found=True, state="SUCCEEDED", source_id="controller",
                       terminal_ns=self.ns, witness_verified=True, stopped_quiet_samples=3, controller_residual_m=0.)
        self.receipts[operation_id] = receipt
        frames = [dict(stamp_ns=self.ns + 50_000_000 * i, xy=[float(self.visits[-1]), 0.],
                       speed_mps=0., angular_rad_s=0.) for i in (1, 2, 3)]
        self.poses[operation_id] = dict(**binding, frame_id="map", source_id="node", samples=frames,
                                        witness_id="seen-" + operation_id)
        self.ns += 160_000_000
        if len(self.receipts) == 1:
            raise ConnectionError("first effect applied, confirmation lost")
        return receipt


def walk(task, start, path, edges, revision):
    """Use public 1.2.1 APIs. The first applied leg is unacknowledged, then reread from SQLite."""
    site = DiscreteSite(start, edges, revision)
    require(start == path[0] and len(path) > 1, "invalid start")
    order = create_work_order(
        work_order_id=task, map_revision=revision,
        stations=[dict(station_id=str(v), x_m=v, y_m=0, estimated_leg_soc_pct=1.) for v in path[1:]])
    with PatrolWorkOrderLedger(":memory:") as ledger:
        ledger.save(order)
        head = PatrolWorkOrderRunner(ledger, site).step(task)
        require(head["active_operation"] and not head["completed_stations"], "missing fault")
        result = PatrolWorkOrderRunner(ledger, site).run_until_terminal_or_limit(task)
        events = ledger.events(task)
    expected = [task + "/leg/" + str(v) for v in site.visits[1:]]
    sealed = [e["operation_id"] for e in events if e["kind"] == "station.sealed"]
    dispatched = [e["operation_id"] for e in events if e["kind"] == "station.dispatching"]
    losses = [e["operation_id"] for e in events if e["kind"] == "station.ack_lost"]
    bound = (expected == site.dispatches == sealed == dispatched
             and expected[:1] == losses == site.queries == [head["active_operation"]["operation_id"]]
             and [c["operation_id"] for c in result["completed_stations"]] == expected
             and result["state"] == "SUCCEEDED" and not result["active_operation"]
             and result["llm_calls"] == 0 and tuple(site.visits) == tuple(path))
    return dict(route=site.visits, dispatched=len(site.dispatches), sealed=len(sealed), checked=bound,
                queried=site.queries, state=result["state"])
