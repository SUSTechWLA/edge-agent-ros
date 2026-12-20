"""Post hoc control. The local model chooses a task family, then Trek plans on live observations."""
import argparse
import asyncio
import gzip
import json
from pathlib import Path
import tempfile
from time import perf_counter

from navigation.open_floor import continuation
from .driver import Gateway, identity, initialize, usable
from .run import ROOT, preflight, save, sha256
from .site import (BUDGET, MODEL, SECONDS, TOKENS, URL, WINDOW, NAV, SEARCH, INSPECT, Site, compact,
                   design, digest, require)

FAMILIES = {NAV: "map", SEARCH: "search", INSPECT: "inspect"}


def question(site, bound=False):
    if bound:
        return ("你在未知楼层。请立即调用无参数的 execute_order 工具执行当前工单。工具已经绑定原始指令，"
                "将逐步接收改令并提交报告。不需要填写任何参数。调用完成后停止。\n"
                "当前观测 "+compact(site.message())+"\n工单 "+site.spec["text"])
    return ("你在未知楼层。请立即调用 execute_order 工具执行以下工单。"
            "选择工单类型 family，建图用 map、找标志用 search、检查会议室用 inspect。"
            "工具将执行已授权的任务流程，逐步接收改令，并提交报告。调用完成后停止。\n"
            "当前观测 "+compact(site.message())+"\n工单 "+site.spec["text"])


async def run_order(spec, bound=False):
    from PhyAgentOS.agent.loop import AgentLoop
    from PhyAgentOS.agent.tools.base import Tool
    from PhyAgentOS.agent.tools.forge_tool_api import ForgeToolStartActionTool, ForgeToolActionStatusTool
    from PhyAgentOS.bus.queue import MessageBus
    from PhyAgentOS.forge.task import AgentTaskCoordinator, ForgeConfig, TaskVerificationContract
    from PhyAgentOS.providers.custom_provider import CustomProvider
    from PhyAgentOS.providers.base import GenerationSettings

    site = Site(spec)
    calls, stages, proposals = [], [], []
    client = Gateway(site)

    class Recorded(CustomProvider):
        async def chat(self, *args, **kwargs):
            require(len(calls) < BUDGET and kwargs["model"] == MODEL and kwargs["temperature"] == 0
                    and kwargs["max_tokens"] == TOKENS, "settings")
            require([t["function"]["name"] for t in kwargs["tools"]] == ["execute_order"], "permissions")
            calls.append(dict(input_digest=digest(kwargs["messages"]), finish="error"))
            return await super().chat(*args, **kwargs)

        def _parse(self, response):
            reply = super()._parse(response)
            calls[-1].update(model=response.model, finish=response.choices[0].finish_reason,
                             text_digest=digest(reply.content), in_tokens=reply.usage["prompt_tokens"],
                             out_tokens=reply.usage["completion_tokens"],
                             tools=[dict(name=t.name, arguments=t.arguments) for t in reply.tool_calls])
            require(usable(calls[-1]), "invalid_model_response")
            return reply

    class WorkflowTool(Tool):
        name = "execute_order"
        description = "选择原工单类型，调用一次即可运行楼层任务流程，接受修订并提交报告。"
        parameters = dict(type="object", properties={"family": dict(type="string", enum=list(FAMILIES.values()))},
                          required=["family"], additionalProperties=False)

        if bound:
            description = "无参数。执行已绑定的原始工单，处理修订并提交报告。"
            parameters = dict(type="object", properties={}, additionalProperties=False)

        async def execute(self, family=None):
            accepted = (family is None if bound else family == FAMILIES[spec["task_family"]]) and not stages
            proposals.append(dict(family=family, call=len(calls), accepted=accepted))
            if not accepted:
                return "工单类型不符或已执行。"
            order = spec["trial_id"]
            state = continuation.start(order, order+"-trace", "station-1", spec["text"], site.view()["site"])
            for _ in range(BUDGET):
                cmd = continuation.decide(state, site.view())
                args = (dict(action="report", target=",".join(cmd["report"]["items"])) if "report" in cmd
                        else dict(action=cmd["kind"], target=cmd["entity"] or cmd["point"]))
                launch = json.loads(await start.execute(task.task_id, "station", args))
                require(launch["ok"], "start_action")
                key = launch["data"]["invocation_id"]
                raw = json.loads(await check.execute(task.task_id, key))
                require(raw["ok"] and raw["data"]["invocation_id"] == key, "status")
                outcome = raw["data"]["result"]
                stages.append(dict(call=len(calls), arguments=args, handle=key, phase=raw["data"]["phase"],
                                   response=digest(outcome)))
                if "report" in cmd:
                    require(cmd["report"] == site.row["report"], "report")
                    return compact(outcome)
                if outcome["result"] != "applied":
                    return compact(outcome)
                witness = site.row["receipts"][-1]
                require(witness["command"] == cmd, "binding")
                for text in outcome["edits"][state["revision"]:]:
                    continuation.amend(state, text, state["revision"])
                continuation.settle(state, witness)
            return "动作预算耗尽。"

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
        loop.tools.register(WorkflowTool())
        prompt = question(site, bound)
        reason, answer = "", None
        site.t0 = perf_counter()
        try:
            answer = await asyncio.wait_for(loop.process_direct(prompt), timeout=SECONDS)
        except asyncio.TimeoutError:
            reason = "time_limit"
        except Exception as exc:
            reason = "loop_"+type(exc).__name__
        finally:
            await loop.close_mcp()
            await provider._client.close()
        if any(not usable(r) for r in calls):
            reason = reason or "model_receipt"
        native = (await coordinator.finalize_task(task.task_id) if stages else coordinator.get_task(task.task_id))
        row = site.finish("phy_bound" if bound else "phy_workflow", reason)
        row.update(turns=[dict(prompt=prompt, first_call=1)], calls=calls, stages=stages, proposals=proposals,
                   answer_digest=digest(answer), native=dict(task=native.status.value,
                   statuses=[e.status for e in native.execution_records], evidence_errors=sorted(set(native.evidence_errors))))
        return row


def own_sha():
    return sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("primary", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--src", type=Path, default=ROOT/".ci-results/tro-rua/phy")
    parser.add_argument("--deps", type=Path, default=ROOT/".ci-results/tro-native/deps")
    parser.add_argument("--bound", action="store_true")
    opts = parser.parse_args()
    meta = json.loads(gzip.decompress(opts.primary.read_bytes()))["meta"]
    base = preflight(opts.src, opts.deps)
    require(all(meta[k] == v for k, v in base.items()), "primary_mismatch")
    opts.out.mkdir(exist_ok=False, parents=True)
    initialize(opts.src.resolve(), opts.deps.resolve())
    require(identity() == meta["model"], "model")
    rows = []
    for item in design():
        result = asyncio.run(run_order(item, opts.bound))
        save(opts.out/(item["trial_id"]+".json"), result)
        rows.append(result)
        print(item["trial_id"], len(result["attempts"]), result["elapsed"], result["halt"],
              result["score"]["success"], result["proposals"][:1], flush=True)
    require(preflight(opts.src, opts.deps) == base and identity() == meta["model"], "drift")
    data = dict(primary=sha256(opts.primary.read_bytes()).hexdigest(), workflow=own_sha(), records=rows)
    (opts.out/"workflow.json.gz").write_bytes(gzip.compress(compact(data).encode("utf8"), mtime=0))
