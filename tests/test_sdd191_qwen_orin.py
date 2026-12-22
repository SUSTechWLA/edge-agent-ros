"""SDD-191. Inspect effective Compose defaults without loading models or site credentials."""
import json
import os
from pathlib import Path
import subprocess
import unittest


ROOT = Path(__file__).resolve().parents[1]
MODEL = "qwen3.5:2b"
EMULATION = "compose/emulate-orin-nx.yaml"


def render(file, **values):
    env = {k: v for k, v in os.environ.items() if not k.startswith(("EDGE_", "COMPOSE_"))}
    env.update(COMPOSE_DISABLE_ENV_FILE="1", **values)
    return json.loads(subprocess.check_output(
        ["docker", "compose", "-f", file, "--profile", "*", "config", "--format", "json"],
        cwd=ROOT, env=env))


class LocalInference(unittest.TestCase):
    def test_text_roles_and_installed_route(self):
        routes = json.loads((ROOT / "model_provider/config/routes.json").read_text(encoding="utf8"))["routes"]
        self.assertEqual(routes[MODEL], {"provider": "ollama", "model": MODEL})
        self.assertIn("qwen3:1.7b", routes)
        self.assertIn("deepseek-flash", routes)
        self.assertIn("qwen2.5:1.5b", routes)
        for file in ("compose.yaml", "compose.hardware.yaml"):
            services = render(file)["services"]
            agent = services["agent"]["environment"]
            self.assertEqual(agent["EDGE_OLLAMA_MODEL"], MODEL)
            self.assertEqual(agent["EDGE_OLLAMA_URL"], "http://model:11434" if file == "compose.yaml" else "")
            for key in ("plugin-design", "software-author", "plugin-author"):
                command = services[key]["command"]
                self.assertEqual(command[command.index("--model") + 1], MODEL, key)

    def test_overrides_and_disconnected_mode(self):
        settings = render("compose.yaml", EDGE_OLLAMA_URL="", EDGE_OLLAMA_MODEL="qwen3:8b",
                          EDGE_CODE_MODEL="local-code")["services"]
        agent = settings["agent"]["environment"]
        self.assertEqual(agent["EDGE_OLLAMA_URL"], "")
        self.assertEqual(agent["EDGE_OLLAMA_MODEL"], "qwen3:8b")
        self.assertIn("local-code", settings["software-author"]["command"])
        custom = render(EMULATION, EDGE_OLLAMA_MODEL="qwen3:8b")["services"]
        self.assertEqual(custom["control-plane"]["environment"]["EDGE_OLLAMA_MODEL"], "qwen3:8b")
        self.assertEqual(custom["model"]["environment"]["EDGE_OLLAMA_MODEL"], "qwen3:8b")

    def test_isolated_budget_and_routing(self):
        stack = render(EMULATION, EDGE_HARDWARE_AUTONOMY_ACK="1", EDGE_OLLAMA_URL="https://invalid.invalid",
                       EDGE_MODEL_LOCAL_URL="https://invalid.invalid")
        self.assertTrue(stack["networks"]["default"]["internal"])
        rows = stack["services"]
        self.assertEqual(set(rows), {"realtime", "control-plane", "model"})
        self.assertEqual(rows["control-plane"]["network_mode"], "service:realtime")
        self.assertIn("--no-gateway", rows["realtime"]["command"])
        self.assertIn("--no-perception", rows["realtime"]["command"])
        for name, cpus, mib in (("realtime", 0.65, 224), ("control-plane", 0.45, 384), ("model", 1.5, 3800)):
            svc = rows[name]
            self.assertEqual(float(svc["cpus"]), cpus)
            self.assertEqual(int(svc["mem_limit"]), mib << 20)
            self.assertEqual(svc["mem_limit"], svc["memswap_limit"])
            self.assertTrue(0 < int(svc["pids_limit"]) <= 128)
            self.assertTrue(svc["read_only"])
            self.assertFalse(svc.get("ports") or svc.get("devices") or svc.get("privileged"))
            self.assertNotEqual(svc.get("network_mode"), "host")
            self.assertTrue(all(v.get("read_only") for v in svc["volumes"] if v["type"] == "bind"))
        control = rows["control-plane"]["environment"]
        self.assertEqual(control["EDGE_SURVEY_MODE"], "isolated_gazebo")
        self.assertNotIn("EDGE_HARDWARE_AUTONOMY_ACK", control)
        self.assertEqual(control["EDGE_OLLAMA_MODEL"], MODEL)
        self.assertEqual(control["EDGE_OLLAMA_URL"], "http://127.0.0.1:8134")
        self.assertEqual(control["EDGE_MODEL_LOCAL_URL"], "http://model:11434")
        self.assertEqual(rows["model"]["environment"]["OLLAMA_NO_CLOUD"], "true")
        weights, = [v for v in rows["model"]["volumes"] if v["type"] == "volume"]
        self.assertTrue(weights["read_only"])
        self.assertEqual(weights["volume"]["subpath"], "models")


if __name__ == "__main__":
    unittest.main()
