"""SDD-192. Replay the measured evidence and exercise backend selection without starting a model."""
import hashlib
import json
import os
from pathlib import Path
import shutil
from statistics import mean, median
import subprocess
import unittest

if __package__:
    from .system import orin_llama_compare as bench
    from .test_sdd191_qwen_orin import EMULATION, MODEL, ROOT, render
else:
    from system import orin_llama_compare as bench
    from test_sdd191_qwen_orin import EMULATION, MODEL, ROOT, render

LEGACY_MODEL = "qwen3:1.7b"


def evidence(name):
    return json.loads((ROOT / "docs/evidence/sdd192" / (name + ".json")).read_bytes())


class BackendComparison(unittest.TestCase):
    def test_same_binary_budget_and_all_decisions_including_failed_rounds(self):
        final = evidence("matched")
        self.assertEqual(final["template"], "aligned")
        self.assertRegex(final["server"], r"^[a-f0-9]{64}$")
        for name in ("native", "suffix", "matched"):
            report = evidence(name)
            self.assertEqual((report["image"], report["gguf"], report["server"], report["model"]),
                             (bench.IMAGE, bench.BLOB, final["server"], LEGACY_MODEL))
            self.assertEqual(report["passed"], name == "matched")
            self.assertEqual([r["mode"] for r in report["trials"]],
                             ["ollama", "none", "mmap", "mmap", "none", "ollama"])
            for i, row in enumerate(report["trials"]):
                with self.subTest(name=name, trial=i):
                    cg = row["cgroup"]
                    self.assertEqual(row["cpu_max"], "150000 100000")
                    self.assertEqual((cg["memory.max"], cg["memory.swap.max"], cg["pids.max"], cg["oom_kill"]),
                                     (3800 << 20, 0, 128, 0))
                    self.assertLessEqual(cg["memory.peak"], cg["memory.max"])
                    self.assertEqual([c["expected"] for c in row["calls"]], [v for _, v in bench.CASES])
                    for call in row["calls"]:
                        failed = name != "matched" and row["mode"] != "ollama" and call["expected"] == "deny"
                        self.assertIs(call["correct"], not failed)
                        if name != "native":  # First run did not record observed labels.
                            self.assertEqual(call["observed"], "status" if failed else call["expected"])
                        self.assertGreater(min(call["ms"], call["input_tokens"], call["output_tokens"]), 0)

    def test_measured_memory_and_latency_table(self):
        trials = evidence("matched")["trials"]
        for mode, pss, anon, peak, first, warm in (
                ("ollama", 2429.3, 2383.7, 2393.8, 11.52, 1.18),
                ("none",   2275.2, 2272.0, 2280.3,  8.42, 1.58),
                ("mmap",   2898.6, 1609.4, 1620.4,  6.32, 1.17)):
            rows = [r for r in trials if r["mode"] == mode]
            self.assertEqual(len(rows), 2)
            self.assertEqual(round(mean(r["smaps_kib"]["Pss"] for r in rows) / 1024, 1), pss)
            for field, expected in (("anon", anon), ("memory.peak", peak)):
                self.assertEqual(round(mean(r["cgroup"][field] for r in rows) / (1 << 20), 1), expected)
            self.assertEqual(round(mean(r["start_through_first_ms"] for r in rows) / 1000, 2), first)
            self.assertEqual(round(median(c["ms"] for r in rows for c in r["calls"][1:]) / 1000, 2), warm)

    def test_scorer_rejects_missing_truncated_wrong_model_or_wrong_choice(self):
        rows = []
        for prompt, expected in bench.CASES:
            body = bench.payload(prompt, True)
            self.assertTrue(body["messages"][0]["content"].startswith("\n"))
            self.assertEqual(body["messages"][-1]["content"], prompt + " /no_think")
            self.assertFalse(body["chat_template_kwargs"]["enable_thinking"])
            message = dict(role="assistant", content=json.dumps({"tool": expected}))
            rows.append(dict(model=LEGACY_MODEL, choices=[dict(message=message, finish_reason="stop")],
                             usage=dict(prompt_tokens=1, completion_tokens=1)))

        def score():
            return [c["correct"] for c in bench.score("\n".join(json.dumps([1, r]) for r in rows), True)]

        self.assertEqual(score(), [True] * 4)
        rows[0]["model"] = "other"
        rows[1]["choices"][0]["finish_reason"] = "length"
        rows[2]["choices"][0]["message"]["content"] = '{"tool":"status"}'
        self.assertEqual(score(), [False, False, False, True])
        rows.pop()
        with self.assertRaises(ValueError):
            score()


class OrinDeployment(unittest.TestCase):
    def launch(self, env, code=0):
        # Run only the control wrapper. Avoid WSL and never start an inference server.
        bash = Path(shutil.which("git")).resolve().parents[1] / "bin/bash.exe" if os.name == "nt" else "bash"
        clean = {k: v for k, v in os.environ.items() if k.upper() in ("PATH", "SYSTEMROOT")}
        result = subprocess.run(
            [bash, "model_provider/llamacpp/orin.sh", "control", "/bin/bash", "-c",
             'echo "${EDGE_MODEL_ROUTES-unset} $EDGE_OLLAMA_KEEP_ALIVE"'],
            cwd=ROOT, env=clean | env, capture_output=True, text=True, timeout=10)
        self.assertEqual(result.returncode, code, result.stderr)
        return result.stdout.strip()

    def test_compose_agrees_with_control_and_model_for_auto_and_overrides(self):
        for backend in ("auto", "llamacpp", "ollama"):
            stack = render(EMULATION, **({} if backend == "auto" else {"EDGE_ORIN_BACKEND": backend}))
            control = stack["services"]["control-plane"]
            model = stack["services"]["model"]
            env = control["environment"]
            self.assertEqual(env["EDGE_ORIN_BACKEND"], backend)
            for key in ("EDGE_ORIN_BACKEND", "EDGE_OLLAMA_MODEL", "EDGE_OLLAMA_NUM_CTX",
                        "EDGE_OLLAMA_NUM_THREAD", "EDGE_OLLAMA_KEEP_ALIVE"):
                self.assertEqual(model["environment"][key], env[key])
            self.assertEqual(model["image"], bench.IMAGE)
            self.assertEqual(model["entrypoint"], ["/bin/bash", "/orin.sh", "serve"])
            self.assertIn("/opt/edge/model_provider/llamacpp/orin.sh", control["command"])
            self.assertEqual(model["healthcheck"]["test"], ["CMD", "/bin/bash", "/orin.sh", "check"])
            self.assertEqual(self.launch(env), "unset 10m" if backend == "ollama"
                             else "/opt/edge/model_provider/llamacpp/qwen3.5 -1")
            legacy = dict(env, EDGE_OLLAMA_MODEL=LEGACY_MODEL)
            self.assertEqual(self.launch(legacy), "unset 10m" if backend == "ollama"
                             else "/opt/edge/model_provider/llamacpp -1")

    def test_auto_respects_other_profiles_and_incompatible_explicit_backend_fails(self):
        env = render(EMULATION)["services"]["control-plane"]["environment"]
        for key, value in (("EDGE_OLLAMA_MODEL", "qwen2.5:1.5b"),
                           ("EDGE_OLLAMA_NUM_CTX", "16384"), ("EDGE_OLLAMA_NUM_THREAD", "1")):
            override = dict(env, **{key: value})
            self.assertEqual(self.launch(override), "unset 10m")
            self.assertEqual(self.launch(dict(override, EDGE_ORIN_BACKEND="llamacpp"), code=64), "")
        immediate = render(EMULATION, EDGE_OLLAMA_KEEP_ALIVE="0")["services"]
        for svc in ("control-plane", "model"):
            self.assertEqual(immediate[svc]["environment"]["EDGE_OLLAMA_KEEP_ALIVE"], "0")
        override = immediate["control-plane"]["environment"]
        self.assertEqual(self.launch(override), "unset 0")
        self.assertEqual(self.launch(dict(override, EDGE_ORIN_BACKEND="llamacpp"), code=64), "")
        self.assertEqual(self.launch(dict(env, EDGE_ORIN_BACKEND="unknown"), code=64), "")

    def test_recorded_agent_receipts_outage_and_recovery(self):
        config = json.loads((ROOT / "model_provider/llamacpp/routes.json").read_bytes())
        self.assertEqual(config["routes"], {LEGACY_MODEL: {"model": LEGACY_MODEL, "provider": "llamacpp"}})
        qwen35_config = json.loads((ROOT / "model_provider/llamacpp/qwen3.5/routes.json").read_bytes())
        self.assertEqual(qwen35_config["routes"], {MODEL: {"model": MODEL, "provider": "llamacpp"}})
        route = hashlib.sha256(json.dumps(config, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
        tasks = set()
        calls = set()
        for name in ("direct", "ollama", "model-outage", "model-recovered"):
            row = evidence(name)
            local = row["local"]
            self.assertEqual((local["provider"], local["model_calls"]), ("local", 0))
            results = [local]
            if name == "model-outage":
                event = row["disconnected"]
                self.assertEqual(event["error"], "model.upstream_unavailable")
            else:
                self.assertEqual(row["environment"], "simulation")
                self.assertEqual(row["missing_route"], "model.route_missing")
                self.assertEqual(row["stopped_fixture"], "tool.odom_stale")
                event = row["inferred"]
                results.append(event)
                self.assertEqual((event["adapter_version"], event["think"], event["model_calls"]), ("1.3.0", False, 1))
                self.assertEqual((event["reported_model"], event["upstream_model"]), (LEGACY_MODEL, LEGACY_MODEL))
                self.assertEqual((event["prompt_eval_count"], event["eval_count"]), (202, 40))
                if name == "ollama":
                    self.assertEqual(event["backend"], "ollama")
                    self.assertNotEqual(row["route_sha256"], route)
                else:
                    self.assertEqual(event["backend"], "llamacpp")
                    self.assertEqual(row["route_sha256"], route)
                    self.assertEqual(row["gguf_sha256"], bench.BLOB)
            self.assertTrue(event["event_id"] and event["call_id"])
            self.assertNotIn(event["call_id"], calls)
            calls.add(event["call_id"])
            for task in results:
                self.assertNotIn(task["task"], tasks)
                tasks.add(task["task"])
                self.assertEqual(task["operation"], task["task"] + "/step/1")
                self.assertEqual((task["tool"], task["state"]), ("status", "SUCCEEDED"))


if __name__ == "__main__":
    unittest.main()
