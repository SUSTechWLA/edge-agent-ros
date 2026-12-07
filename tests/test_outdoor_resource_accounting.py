"""SDD-075 AC-4 / R11. Real Linux process trees and cgroup limits; no vehicle interfaces."""
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tests" / "system"))
from outdoor_reloc_end_to_end_sim import LinuxProcess, ServiceResourceSampler, _container_budget, _require_orin_budget


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux /proc and cgroups required")
class OutdoorResourceAccounting(unittest.TestCase):
    def test_pid_reuse_idle_and_overlapping_ownership(self):
        sampler = ServiceResourceSampler()
        # Same instance found by two paths, then different process reuses its PID.
        def row(pid, parent, session, start, ticks):
            return LinuxProcess(pid, parent, session, start, ticks, 2**20, "S")
        leader = row(400001, 1, 400001, 10, 0)
        old = row(400002, leader.pid, leader.pid, 11, 100)
        sampler.roots[leader.identity] = "service"
        self.assertEqual(sampler._account({r.pid:r for r in (leader,old)}, 1)["service"], 2*2**20)
        new = row(old.pid, leader.pid, leader.pid, 22, 7)
        sampler._account({r.pid:r for r in (leader,new)}, 2)
        self.assertEqual(sampler.processes[new.identity]["sampled_cpu_ticks"], 0)
        self.assertEqual(sampler.peak_cpu, 0)
        sampler._account({}, 3)
        self.assertFalse(sampler.previous)
        recycled = row(leader.pid, 1, leader.pid, 33, 99)
        self.assertFalse(sampler._account({recycled.pid:recycled}, 4))

    @unittest.skipUnless(shutil.which("c++"), "native C++ compiler required")
    def test_real_native_grandchild_reparent_restart_and_limits(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)
            native = path / "cpu_memory_worker"
            src = path / "worker.cpp"
            src.write_text("""#include <cstdint>
#include <vector>
int main() {
    std::vector<unsigned char> pages(24 * 1024 * 1024, 1);
    volatile unsigned char *memory = pages.data();
    uint64_t index = 0;
    for (;;) { memory[index] += 1; if (++index == pages.size()) index = 0; }
}
""")
            subprocess.run(["c++", "-std=c++17", "-O2", str(src), "-o", str(native)], check=True)
            # An intermediate process and worker remain after the root launcher exits.
            intermediate = "import subprocess,sys; child=subprocess.Popen([sys.argv[1]]); child.wait()"
            launcher = ("import subprocess,sys,time; from pathlib import Path; "
                        "subprocess.Popen([sys.executable,'-c',sys.argv[1],sys.argv[2]]); "
                        "p=Path(sys.argv[3]); "
                        "exec('while not p.exists(): time.sleep(.02)')")
            sampler = ServiceResourceSampler()
            recorded = []
            for generation in range(2):
                finish = path / str(generation)
                root = subprocess.Popen([sys.executable,"-c",launcher,intermediate,str(native),str(finish)],
                                        start_new_session=True)
                try:
                    sampler.register("worker",root)
                    sampler.register("worker",root)
                    deadline = time.monotonic()+8
                    while time.monotonic()<deadline:
                        rss = sampler.sample()
                        found = [p for p in sampler.processes.values() if p["exe"]==native.name and
                                 p["pid"] not in recorded and p["sampled_cpu_ticks"]>0 and p["peak_rss_mib"]>=20]
                        if found:
                            worker = found[0]
                            break
                        time.sleep(.05)
                    else:
                        self.fail(f"native grandchild CPU and RSS missing: {sampler.report()}")
                    self.assertGreater(rss["worker"],worker["peak_rss_mib"]*2**20)
                    recorded.append(worker["pid"])
                    finish.touch()
                    root.wait(timeout=3)
                    self.assertGreater(sampler.sample()["worker"],20*2**20)
                    self.assertIn((worker["pid"],worker["start_ticks"]),sampler.previous)
                finally:
                    try:
                        os.killpg(root.pid,signal.SIGTERM)
                    except ProcessLookupError:
                        pass
                    root.wait(timeout=3)
                for _ in range(40):
                    if not sampler.sample(): break
                    time.sleep(.025)
                self.assertFalse(sampler.previous)
                self.assertFalse(sampler.roots)
            report = sampler.report()
            self.assertEqual(len([r for r in report["processes"] if r["exe"]==native.name]),2)
            budget,usage = _container_budget()
            self.assertGreater(int(usage.read_text()),0)
            if os.environ.get("R11_EXPECT_SMALL_CGROUP")=="1":
                self.assertEqual((budget["docker_cpu_limit_cores"],budget["docker_mem_limit_mb"],
                                  budget["docker_swap_limit_mb"],budget["docker_pids_limit"]),(1.25,256,0,64))
                with self.assertRaisesRegex(RuntimeError,"budget mismatch"): _require_orin_budget(budget)
            destination = os.environ.get("R11_EVIDENCE_DIR")
            if destination:
                Path(destination,"native.json").write_text(json.dumps({"budget":budget,"sampler":report,
                    "survived_root_exit":True,"empty_after_group_exit":True,"generations":2},indent=2)+"\n")

    @unittest.skipUnless(shutil.which("ros2") and os.environ.get("R11_ROS_FIXTURE")=="1",
                         "dedicated offline ROS simulation image required")
    def test_ros2_run_cpp_nodes(self):
        sampler=ServiceResourceSampler()
        roots=[]
        with tempfile.TemporaryDirectory() as temp:
            try:
                for name in ("edge_core","edge_gateway"):
                    cmd=["ros2","run",name,name+"_node"]
                    if name=="edge_core": cmd+=["--ros-args","-p","db_path:="+str(Path(temp,"core.db"))]
                    proc=subprocess.Popen(cmd,start_new_session=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                    roots.append(proc)
                    sampler.register(name,proc)
                deadline=time.monotonic()+12
                expected={(s,s+"_node") for s in ("edge_core","edge_gateway")}
                while time.monotonic()<deadline:
                    sampler.sample()
                    observed={(p["service"],p["exe"]) for p in sampler.processes.values() if p["peak_rss_mib"]>0}
                    if expected <= observed and sampler.cpu_windows>1:break
                    self.assertTrue(all(p.poll() is None for p in roots))
                    time.sleep(.1)
                self.assertTrue(expected <= observed)
                # Include runtime intervals for the ELF processes after discovery.
                for _ in range(10):
                    time.sleep(.1)
                    sampler.sample()
                for p in roots:
                    self.assertIn(p.pid,{ident[0] for ident in sampler.previous})
                destination=os.environ.get("R11_EVIDENCE_DIR")
                if destination:
                    Path(destination,"ros.json").write_text(json.dumps(sampler.report(),indent=2)+"\n")
            finally:
                for p in roots:
                    try:os.killpg(p.pid,signal.SIGTERM)
                    except ProcessLookupError:pass
                for p in roots:p.wait(timeout=5)


if __name__=="__main__":
    unittest.main()
