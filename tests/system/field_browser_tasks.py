"""Connect the isolated LAS fixtures to Chromium through the production Console."""
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import Request, urlopen


ROOT = Path(__file__).resolve().parents[2]
AGENT = "http://127.0.0.1:8090"


class TaskInput:
    def __init__(self, work: Path, output: Path, processes: list):
        self.exchange = None
        if os.getenv("EDGE_FIELD_BROWSER") != "1":
            return
        if os.environ.get("ROS_LOCALHOST_ONLY") != "1":
            raise RuntimeError("field browser acceptance requires a private ROS graph")
        self.exchange = output / "browser-exchange"
        self.exchange.mkdir()
        env = dict(os.environ, EDGE_ENVIRONMENT="simulation", EDGE_ROBOT_ID="las-field-twin",
                   EDGE_AGENT_URL=AGENT, EDGE_FACTS_URL=AGENT,
                   EDGE_SURVEY_URL="http://127.0.0.1:8139", EDGE_CONSOLE_DIR=str(work / "console"),
                   EDGE_WEB_DIR=str(ROOT / "console/web"), EDGE_TELEMETRY_MAX_MB="64",
                   EDGE_HTTP_BIND="0.0.0.0", EDGE_HTTP_PORT="8080", EDGE_BASE_FRAME="base_foot")
        with (output / "console.log").open("wb") as log:
            console = subprocess.Popen(
                [sys.executable, "-Bu", str(ROOT / "console/server/main.py")],
                env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True,
            )
        processes.append(console)

    def action(self, case: str, **command) -> dict:
        if self.exchange is None:
            raise RuntimeError("browser exchange was not enabled")
        request = self.exchange / f"{case}.request.json"
        temp = request.with_suffix(".tmp")
        temp.write_text(json.dumps(command, ensure_ascii=False), encoding="utf-8")
        temp.replace(request)
        response = self.exchange / f"{case}.response.json"
        deadline = time.monotonic() + 75
        while time.monotonic() < deadline:
            if response.is_file():
                result = json.loads(response.read_text(encoding="utf-8"))
                if not result.get("ok"):
                    raise RuntimeError(f"{case}: {result.get('error', 'browser failed')}")
                return result
            time.sleep(.12)
        raise TimeoutError(f"{case}: Chromium returned no receipt; check the exchange and Console log")

    def submit(self, case: str, text: str) -> str:
        if self.exchange is None:
            data = json.dumps({"id": case, "text": text}, ensure_ascii=False).encode("utf-8")
            request = Request(AGENT + "/agent/tasks", data=data, headers={"Content-Type": "application/json"})
            with urlopen(request, timeout=10) as response:
                response.read()
            return case
        result = self.action(case, action="submit", text=text)
        task_id = result.get("task_id")
        posts = [r for r in result["requests"] if r["method"] == "POST" and r["path"] == "/agent/tasks"]
        if (not task_id or len(posts) != 1 or posts[0].get("status") not in (200, 201, 202)
                or posts[0]["body"] != {"id": task_id, "text": text}
                or not any(row["trusted"] and row["id"] == "task-submit" for row in result["clicks"])
                or not any(row["trusted"] and row["text"] == text for row in result["inputs"])):
            raise AssertionError(f"{case}: Chromium submission receipt did not match the task: {result}")
        return task_id
