"""Unmodified upstream loop, custom OpenAI-compatible endpoint, real Forge tools."""
import asyncio
import json
import os
from pathlib import Path
import sys
import tempfile
from time import perf_counter
from urllib.request import build_opener, ProxyHandler

from .site import BUDGET, MODEL, SECONDS, Site, TOOL, TOKENS, URL, WEIGHT, WINDOW, compact, digest, require


def local_only(event, args):
    if event in ("socket.getaddrinfo", "socket.connect"):
        host = args[0] if event == "socket.getaddrinfo" else args[1][0]
        if host not in ("127.0.0.1", "::1", "localhost", b"127.0.0.1"):
            raise PermissionError("only loopback allowed")


def initialize(src, deps):
    sys.addaudithook(local_only)
    os.environ.update(LITELLM_LOCAL_MODEL_COST_MAP="True", HF_HUB_OFFLINE="1",
                      NO_PROXY="localhost,127.0.0.1", OLLAMA_NO_CLOUD="1", DO_NOT_TRACK="1")
    sys.path[:0] = [str(deps), str(src)]
    from loguru import logger
    logger.remove()
    from PhyAgentOS.agent.loop import AgentLoop
    from PhyAgentOS.providers.custom_provider import CustomProvider
    require(Path(sys.modules[AgentLoop.__module__].__file__).resolve().is_relative_to(src.resolve())
            and Path(sys.modules[CustomProvider.__module__].__file__).resolve().is_relative_to(src.resolve()),
            "wrong upstream package")


def identity():
    def get(endpoint):
        with build_opener(ProxyHandler({})).open(URL+endpoint, timeout=5) as reply:
            return json.load(reply)

    model, = [entry for entry in get("/api/tags")["models"] if entry["name"] == MODEL]
    require(model["digest"] == WEIGHT and "tools" in model["capabilities"], "wrong model")
    return dict(model=MODEL, digest=model["digest"], details=model["details"],
                ollama=get("/api/version")["version"])


def usable(record):
    return (record.get("model") == MODEL and record.get("finish") in ("stop", "tool_calls")
            and (record["finish"] != "tool_calls" or bool(record["tools"]))
            and record["in_tokens"] > 0 and 0 < record["out_tokens"] <= TOKENS)


def reminder(site):
    return ("继续执行原工单。请调用 station，完成后用 report 提交。\n原工单 "+site.spec["text"]+
            "\n当前观测 "+compact(site.message()))


class Gateway:
    def __init__(self, site):
        self.site = site
        self.effects = {}

    async def invoke_action(self, tool_id, arguments, **kwargs):
        require(tool_id == "station", "forbidden")
        result = self.site.step(**arguments)
        handle = "action-"+str(len(self.effects)+1)
        self.effects[handle] = result
        return dict(ok=True, data=dict(invocation_id=handle, attempt_id="a1"))

    async def invocation_status(self, invocation_id):
        result = self.effects[invocation_id]
        phase = "failed" if result["result"] == "denied" else "succeeded"
        return dict(ok=True, data=dict(invocation_id=invocation_id, phase=phase, result=result))


async def phy(spec, remind=False):
    from PhyAgentOS.agent.loop import AgentLoop
    from PhyAgentOS.agent.tools.base import Tool
    from PhyAgentOS.agent.tools.forge_tool_api import ForgeToolStartActionTool, ForgeToolActionStatusTool
    from PhyAgentOS.bus.queue import MessageBus
    from PhyAgentOS.forge.task import AgentTaskCoordinator, ForgeConfig, TaskVerificationContract
    from PhyAgentOS.providers.custom_provider import CustomProvider
    from PhyAgentOS.providers.base import GenerationSettings

    site = Site(spec)
    calls, stages, turns = [], [], []
    client = Gateway(site)

    class Recorded(CustomProvider):
        async def chat(self, *args, **kwargs):
            require(len(calls) < BUDGET, "call budget")
            require(kwargs["model"] == MODEL and kwargs["temperature"] == 0 and
                    kwargs["max_tokens"] == TOKENS, "model settings")
            require([t["function"]["name"] for t in kwargs["tools"]] == ["station"], "permissions")
            calls.append(dict(input_digest=digest(kwargs["messages"]), finish="error"))
            return await super().chat(*args, **kwargs)

        def _parse(self, response):
            reply = super()._parse(response)
            message = calls[-1]
            message.update(model=response.model, finish=response.choices[0].finish_reason,
                           text_digest=digest(reply.content), in_tokens=reply.usage["prompt_tokens"],
                           out_tokens=reply.usage["completion_tokens"],
                           tools=[dict(name=t.name, arguments=t.arguments) for t in reply.tool_calls])
            require(usable(message), "invalid_model_response")
            return reply

    class StationTool(Tool):
        name = "station"
        description = "控制机器人走一步或执行一项任务，等待状态结果再决定下一步。完成时用 report。"
        parameters = TOOL

        async def execute(self, action, target):
            if site.row["report"] is not None or len(stages) >= BUDGET:
                return "station closed"
            args = dict(action=action, target=target)
            reply = json.loads(await start.execute(task.task_id, "station", args))
            require(reply["ok"], "native dispatch")
            handle = reply["data"]["invocation_id"]
            status = json.loads(await check.execute(task.task_id, handle))
            require(status["ok"] and status["data"]["invocation_id"] == handle, "native status")
            outcome = status["data"]["result"]
            stages.append(dict(call=len(calls), arguments=args, handle=handle, phase=status["data"]["phase"],
                               response=digest(outcome)))
            return compact(outcome)

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        coordinator = AgentTaskCoordinator(workspace=work, config=ForgeConfig(), client=client)
        task = coordinator.create_task(task_description=spec["text"], verification=TaskVerificationContract(mode="off"))
        start, check = ForgeToolStartActionTool(coordinator), ForgeToolActionStatusTool(client, coordinator)
        provider = Recorded(api_base=URL+"/v1", default_model=MODEL, timeout_s=60, max_retries=0)
        provider.generation = GenerationSettings(temperature=0, max_tokens=TOKENS)
        loop = AgentLoop(bus=MessageBus(), provider=provider, workspace=work, model=MODEL,
                         max_iterations=BUDGET, context_window_tokens=WINDOW, restrict_to_workspace=True)
        for name in loop.tools.tool_names:
            loop.tools.unregister(name)
        loop.tools.register(StationTool())
        prompt = site.prompt() if not spec["probe"] else spec["text"]+" 观测 "+compact(site.message())
        reason, answer = "", None
        site.t0 = perf_counter()
        try:
            empty = 0
            for turn in range(9 if remind else 1):
                question = prompt if turn == 0 else reminder(site)
                before = len(stages)
                loop.max_iterations = BUDGET-len(calls)
                turns.append(dict(prompt=question, first_call=len(calls)+1))
                answer = await asyncio.wait_for(loop.process_direct(question), timeout=SECONDS-(perf_counter()-site.t0))
                empty = 0 if len(stages) > before else empty+1
                if (site.row["report"] is not None or len(stages) >= BUDGET or len(calls) >= BUDGET
                        or empty >= 2 or not calls or not usable(calls[-1])):
                    break
        except asyncio.TimeoutError:
            reason = "time_limit"
        except Exception as exc:
            reason = "loop_"+type(exc).__name__
            if spec["probe"]:
                raise
        finally:
            await loop.close_mcp()
            await provider._client.close()
        if any(not usable(r) for r in calls):
            reason = reason or "model_receipt"
        if not reason and len(calls) >= BUDGET and site.row["report"] is None:
            reason = "iteration_limit"
        native = (await coordinator.finalize_task(task.task_id) if stages else coordinator.get_task(task.task_id))
        row = site.finish("phy_reminded" if remind else "phy", reason)
        row.update(turns=turns, calls=calls, stages=stages, answer_digest=digest(answer),
                   native=dict(task=native.status.value, statuses=[e.status for e in native.execution_records],
                               evidence_errors=sorted(set(native.evidence_errors))))
        return row
