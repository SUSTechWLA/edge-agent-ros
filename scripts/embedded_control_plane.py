"""Single-interpreter embedded Python control plane 1.3.0 for Edge Orin NX / RK3588 (SDD-077 / SDD-084).

Consolidates the low-frequency orchestration & provider services (`agent`,
`task-facts`, `session`, `evidence`, `model_provider`, `survey_providers`,
`survey_session`, and optional `slam_gnss_bridge`) into one Python interpreter
and one `rclpy` context while preserving every public HTTP port (`8090`, `8091`,
`8125`, `8126`, `8134`, `8138`, `8139`), `ServiceSnapshot` draining/binding checks,
and Definition / Provider / Consumer boundaries.
"""
from __future__ import annotations

import argparse
from contextlib import ExitStack
from functools import partial
from http.server import ThreadingHTTPServer
import logging
import os
from pathlib import Path
import shlex
import signal
import sys
import threading

ROOT = Path(__file__).resolve().parents[1]
for extra in (str(ROOT / "model_provider"), str(ROOT / "agent"), str(ROOT)):
    if extra not in sys.path:
        sys.path.insert(0, extra)


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--version", action="version", version="embedded_control_plane 1.3.0")
    parser.add_argument("--agent-bind", default=os.getenv("EDGE_AGENT_BIND", "127.0.0.1"))
    parser.add_argument("--agent-port", type=int, default=int(os.getenv("EDGE_AGENT_PORT", "8090")))
    parser.add_argument("--agent-odom-topic", default=os.getenv("EDGE_AGENT_ODOM_TOPIC", "/edge/perception/pose"))
    parser.add_argument("--task-dir", default=os.getenv("EDGE_TASK_DIR", "/var/lib/edge-tasks"))

    parser.add_argument("--enable-facts", action="store_true",
                        default=os.getenv("EDGE_ENABLE_FACTS", "1") == "1")
    parser.add_argument("--facts-bind", default=os.getenv("EDGE_FACTS_BIND", "127.0.0.1"))
    parser.add_argument("--facts-port", type=int, default=int(os.getenv("EDGE_FACTS_PORT", "8091")))

    parser.add_argument("--enable-session", action="store_true",
                        default=os.getenv("EDGE_ENABLE_SESSION", "0") == "1")
    parser.add_argument("--session-bind", default=os.getenv("EDGE_SESSION_BIND", "127.0.0.1"))
    parser.add_argument("--session-port", type=int, default=int(os.getenv("EDGE_SESSION_PORT", "8126")))

    parser.add_argument("--enable-evidence", action="store_true",
                        default=os.getenv("EDGE_ENABLE_EVIDENCE", "0") == "1")
    parser.add_argument("--evidence-bind", default=os.getenv("EDGE_EVIDENCE_BIND", "127.0.0.1"))
    parser.add_argument("--evidence-port", type=int, default=int(os.getenv("EDGE_EVIDENCE_PORT", "8125")))

    parser.add_argument("--providers-bind", default=os.getenv("EDGE_PROVIDERS_BIND", "127.0.0.1"))
    parser.add_argument("--providers-port", type=int, default=int(os.getenv("EDGE_PROVIDERS_PORT", "8138")))
    parser.add_argument("--maps-state", default=os.getenv("EDGE_MAPS_STATE", "/var/lib/edge-survey-maps"))

    parser.add_argument("--survey-port", type=int, default=int(os.getenv("EDGE_SURVEY_PORT", "8139")))

    parser.add_argument("--enable-model-provider", action="store_true",
                        default=os.getenv("EDGE_ENABLE_MODEL_PROVIDER", "1") == "1")
    parser.add_argument("--model-bind", default=os.getenv("EDGE_MODEL_BIND", "127.0.0.1"))
    parser.add_argument("--model-port", type=int, default=int(os.getenv("EDGE_MODEL_PORT", "8134")))
    parser.add_argument("--model-routes", default=os.getenv("EDGE_MODEL_ROUTES", "/etc/edge/model-routes"))
    parser.add_argument("--model-journal", default=os.getenv(
        "EDGE_MODEL_JOURNAL", "/var/lib/edge-model-journal/module-events.sqlite"))

    parser.add_argument("--enable-gnss-bridge", action="store_true",
                        default=os.getenv("EDGE_ENABLE_GNSS_BRIDGE", "0") == "1")
    parser.add_argument("--slam-bridge-backend",
                        default=os.getenv("EDGE_SLAM_BRIDGE_BACKEND", "auto"),
                        choices=("auto", "cpp", "python"),
                        help="High-freq SLAM/GNSS bridge owner: cpp (edge_perception_cpp/slam_gnss_bridge_node) "
                             "or python compatibility fallback.")
    parser.add_argument("--gnss-bridge-args", default=os.getenv("EDGE_GNSS_BRIDGE_ARGS", ""))
    return parser.parse_known_args(argv)


def main(argv=None):
    args, ros_argv = parse_args(argv)

    import rclpy
    from rclpy.executors import ExternalShutdownException, SingleThreadedExecutor

    import agent.facts_server as facts_srv
    import agent.service as agent_svc
    from author_tool import writer_lock
    from exploration.site_config import site_config
    from exploration.survey_providers import Handler as ProvidersHandler, SurveyProviderHTTP, build_provider_endpoints
    from exploration.survey_ros import Rover
    from exploration.survey_service import Handler as SurveyHandler, validate_survey_runtime_env
    from exploration.survey_session import Survey, register_inprocess_endpoints
    from model_provider.provider import Adapter as ModelAdapter, Server as ModelServer
    from module_journal import ModuleJournal

    runtime_spec = validate_survey_runtime_env()
    s_cfg = site_config(os.environ["EDGE_SURVEY_CONFIG"])
    s_cfg["environment"] = runtime_spec["environment"]
    if os.environ.get("EDGE_SURVEY_DYNAMIC_RECOVERY") == "1":
        timeout = int(os.environ.get("EDGE_SURVEY_CLEARANCE_TIMEOUT_S", "38"))
        if not 8 <= timeout <= 55:
            raise ValueError("clearance_review_timeout_outside_budget")
        s_cfg["clearance_timeout_s"] = timeout

    stop_event = threading.Event()
    servers = []
    closables = []

    with ExitStack() as stack:
        task_dir = Path(args.task_dir)
        task_dir.mkdir(parents=True, exist_ok=True)

        # 1. Planning and MapStore HTTP service (:8138) + identity-bound in-process table
        survey_reg_dir = os.environ.get("EDGE_SURVEY_REGISTRY") or str(Path(os.getenv("EDGE_PLUGINS_DIR", "/etc/edge/plugins")) / "runtime")
        provider_endpoints = build_provider_endpoints(args.maps_state, role="all")
        register_inprocess_endpoints(
            f"http://{args.providers_bind}:{args.providers_port}",
            provider_endpoints,
            directory=survey_reg_dir,
        )
        if args.providers_bind == "0.0.0.0":
            register_inprocess_endpoints(
                f"http://127.0.0.1:{args.providers_port}",
                provider_endpoints,
                directory=survey_reg_dir,
            )
        providers_http = SurveyProviderHTTP((args.providers_bind, args.providers_port), provider_endpoints, ProvidersHandler)
        servers.append(providers_http)
        threading.Thread(target=providers_http.serve_forever, name="survey-providers-http", daemon=True).start()

        # 2. Public read-only Task Facts endpoint (:8091)
        if args.enable_facts:
            facts_http = facts_srv.make_server((args.facts_bind, args.facts_port), task_dir)
            servers.append(facts_http)
            threading.Thread(target=facts_http.serve_forever, name="task-facts-http", daemon=True).start()

        # 3. Optional Session (:8126) & Evidence (:8125) read providers
        console_port = os.getenv("EDGE_CONSOLE_PORT", "8765")
        if args.enable_session:
            from sessions_plugin.provider import Handler as SessionHandler, SessionProvider
            from sessions_plugin.source import SessionSource

            sess_journal = Path(os.getenv("EDGE_SESSION_JOURNAL", "/var/lib/edge-session/session.default/module-events.sqlite"))
            sess_journal.parent.mkdir(parents=True, exist_ok=True)
            sess_prov = SessionProvider(
                SessionSource(os.getenv("EDGE_SESSION_SOURCE", f"http://127.0.0.1:{console_port}")),
                str(sess_journal),
                os.getenv("EDGE_SESSION_PLUGIN_ID", "session.default"),
                os.getenv("EDGE_SESSION_PLUGIN_VERSION", "1"),
            )
            closables.append(sess_prov)
            sess_http = ThreadingHTTPServer((args.session_bind, args.session_port), partial(SessionHandler, provider=sess_prov))
            servers.append(sess_http)
            threading.Thread(target=sess_http.serve_forever, name="session-provider-http", daemon=True).start()

        if args.enable_evidence:
            from edge_contracts.evidence_client import PublicSource
            from evidence.provider import EvidenceProvider, Handler as EvidenceHandler

            ev_journal = Path(os.getenv("EDGE_EVIDENCE_JOURNAL", "/var/lib/edge-evidence/evidence.query/module-events.sqlite"))
            ev_journal.parent.mkdir(parents=True, exist_ok=True)
            ev_prov = EvidenceProvider(
                PublicSource(os.getenv("EDGE_EVIDENCE_SOURCE", f"http://127.0.0.1:{console_port}")),
                str(ev_journal),
            )
            closables.append(ev_prov)
            ev_http = ThreadingHTTPServer((args.evidence_bind, args.evidence_port), partial(EvidenceHandler, provider=ev_prov))
            servers.append(ev_http)
            threading.Thread(target=ev_http.serve_forever, name="evidence-provider-http", daemon=True).start()

        # 4. Optional Ollama / Frontier cloud Model Adapter (:8134)
        routes_path = Path(args.model_routes)
        if args.enable_model_provider and routes_path.exists():
            m_journal_path = Path(args.model_journal)
            m_journal_path.parent.mkdir(parents=True, exist_ok=True)
            stack.enter_context(writer_lock(m_journal_path.parent))
            model_journal_obj = ModuleJournal(m_journal_path)
            closables.append(model_journal_obj)
            model_http = ModelServer((args.model_bind, args.model_port), ModelAdapter(routes_path, model_journal_obj))
            servers.append(model_http)
            threading.Thread(target=model_http.serve_forever, name="model-provider-http", daemon=True).start()

        # 5. Single shared rclpy context
        rclpy.init(args=ros_argv)

        journal = agent_svc.Journal(task_dir)
        bridge_url = os.getenv("EDGE_CORE_BRIDGE_URL", "").strip()
        bg_exec = None
        bg_nodes = []
        if bridge_url:
            robot = agent_svc.HttpCoreRobot(bridge_url)
            keep_running = lambda: not stop_event.is_set()
        else:
            robot = agent_svc.Robot(odom_topic=args.agent_odom_topic)
            bg_nodes.append(getattr(robot, "ros_node", robot))
            keep_running = rclpy.ok

        use_python_gnss_bridge = (
            args.enable_gnss_bridge
            and args.slam_bridge_backend != "cpp"
            and not (args.slam_bridge_backend == "auto" and os.getenv("EDGE_USE_CPP_VIZ") == "1")
        )
        if args.enable_gnss_bridge and not use_python_gnss_bridge:
            logging.info(
                "Skipping legacy Python slam_gnss_bridge because C++20 slam_gnss_bridge_node is primary "
                "(set EDGE_SLAM_BRIDGE_BACKEND=python to force compatibility fallback)."
            )
        if use_python_gnss_bridge:
            from perception.slam_gnss_bridge import create_slam_gnss_bridge_node

            gnss_node = create_slam_gnss_bridge_node(shlex.split(args.gnss_bridge_args))
            bg_nodes.append(gnss_node)

        if bg_nodes:
            bg_exec = SingleThreadedExecutor()
            for nd in bg_nodes:
                bg_exec.add_node(nd)

            def _spin_background_ros():
                try:
                    bg_exec.spin()
                except (ExternalShutdownException, KeyboardInterrupt):
                    pass

            threading.Thread(target=_spin_background_ros, name="embedded-bg-ros-spin", daemon=True).start()

        for planning_mode in (True, False):
            threading.Thread(
                target=agent_svc.worker,
                args=(journal, robot, planning_mode, False, keep_running),
                name=f"agent-worker-{'plan' if planning_mode else 'exec'}",
                daemon=True,
            ).start()
        threading.Thread(
            target=agent_svc.worker,
            args=(journal, robot, False, True, keep_running),
            name="agent-worker-verify",
            daemon=True,
        ).start()

        max_workers = int(os.getenv("EDGE_AGENT_MAX_HTTP_WORKERS", "12"))
        agent_http = agent_svc.BoundedThreadingHTTPServer(
            (args.agent_bind, args.agent_port), agent_svc.Handler, max_workers=max_workers,
        )
        agent_http.engine_mode = "python_zero_rclpy" if bridge_url else "python_rclpy"
        agent_http.transport_name = robot.transport_name
        agent_http.core_bridge_url = bridge_url or None
        agent_http.task_db = task_dir / "tasks.db"
        agent_http.registry_db = task_dir / "module-events.sqlite"
        agent_http.journal = journal
        agent_http.registry_observer = agent_svc.runtime_plugins.RegistryObserver(agent_http.registry_db)
        monitor_thread = threading.Thread(
            target=agent_http.registry_observer.run,
            args=(stop_event,),
            name="agent-registry-observer",
            daemon=True,
        )
        monitor_thread.start()
        if agent_svc.host.enabled():
            threading.Thread(target=journal.settle_soft, args=(stop_event,), name="agent-soft-settle", daemon=True).start()
        servers.append(agent_http)
        threading.Thread(target=agent_http.serve_forever, name="agent-http", daemon=True).start()

        # 6. Survey Session (:8139) + low-overhead main ROS spin loop for Rover
        rover = Rover(
            runtime_spec["reset_service"],
            runtime_spec["semantic_topic"],
            use_sim_clock=runtime_spec["use_sim_clock"],
            scan_frames=runtime_spec["scan_frames"],
            base_frames=runtime_spec["base_frames"],
            odom_frame=runtime_spec["odom_frame"],
            pose_topic=os.environ.get("EDGE_SURVEY_POSE_TOPIC", "/edge/perception/pose"),
            map_topic=os.environ.get("EDGE_SURVEY_MAP_TOPIC", "/edge/perception/map"),
            allow_soft_epoch_reset=runtime_spec["allow_soft_epoch_reset"],
        )
        survey = Survey(
            rover,
            s_cfg,
            os.environ["EDGE_SURVEY_STATE"],
            Path(os.environ["EDGE_SURVEY_REGISTRY"]),
            os.environ.get("EDGE_SURVEY_AGENT", f"http://127.0.0.1:{args.agent_port}"),
        )
        if getattr(survey, "_wal_store", None) is not None:
            closables.append(survey._wal_store)
        survey_bind = runtime_spec["bind_host"]
        survey_http = ThreadingHTTPServer((survey_bind, args.survey_port), SurveyHandler)
        survey_http.survey = survey
        survey_http.environment = runtime_spec["environment"]
        servers.append(survey_http)
        threading.Thread(target=survey_http.serve_forever, name="survey-session-http", daemon=True).start()

        def _handle_signal(_signum, _frame):
            stop_event.set()
            rclpy.try_shutdown()

        signal.signal(signal.SIGTERM, _handle_signal)
        signal.signal(signal.SIGINT, _handle_signal)

        try:
            while rclpy.ok() and not stop_event.is_set():
                rover.spin()
                survey.tick()
        except (KeyboardInterrupt, ExternalShutdownException):
            pass
        except Exception:
            logging.exception("embedded control plane loop unavailable")
            raise
        finally:
            stop_event.set()
            try:
                survey.save(force_json=True)
            except Exception:
                pass
            for srv in reversed(servers):
                try:
                    srv.shutdown()
                    srv.server_close()
                except Exception:
                    pass
            monitor_thread.join(timeout=1.5)
            if bg_exec is not None:
                try:
                    bg_exec.shutdown(timeout_sec=1.0)
                except Exception:
                    pass
            for node in (rover, *bg_nodes):
                if hasattr(node, "destroy_node"):
                    try:
                        node.destroy_node()
                    except Exception:
                        pass
            for obj in reversed(closables):
                try:
                    obj.close()
                except Exception:
                    pass
            rclpy.try_shutdown()


if __name__ == "__main__":
    main()
