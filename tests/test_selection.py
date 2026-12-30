"""Select consumer tests by the changed producer. Unknown paths require the full suite."""
import fnmatch
import subprocess
import unittest

STAGES = ("repository", "planner", "agent-contracts", "observations", "scene-contracts",
          "core", "motion-sensors", "motion-world", "agent-faults", "resilience",
          "console-missions", "places", "scene-binding", "scene-outage", "clock-reset", "ui", "model", "board",
          "plugin-isolation", "campus-world", "rover-commissioning")
R = "repository"
AGENT = ("planner", "agent-contracts", "agent-faults", "resilience", "console-missions",
         "places", "scene-binding", "ui", "model")
SCENE = ("scene-contracts", "places", "scene-binding", "scene-outage")
OBS = ("observations", "console-missions", "places", "scene-binding", "scene-outage", "clock-reset", "ui", "model")
MOTION = ("core", "motion-sensors", "motion-world", "resilience", "agent-faults", "console-missions",
          "places", "scene-binding", "scene-outage")
RULES = [
    # SDD-199. A version pin affects every consumer of the registered experiment.
    (("scripts/sdd199_experiment_release.py",
      "tests/test_sdd199_experiment_release.py"), STAGES),
    (("research/trek-194/*", "tests/test_trek194_offline.py"), (R,)),
    (("tests/test_sdd192_llama.py", "tests/system/orin_llama_compare.py", "model_provider/llamacpp/*",
      "tests/test_sdd191_qwen_orin.py", "tests/system/orin_qwen_probe.py", "compose/emulate-orin-nx.yaml",
      "scripts/import-qwen.ps1"), ("planner", "agent-contracts", "agent-faults", "model", "board", "plugin-isolation",
                                   "observations", "ui", "campus-world", "rover-commissioning")),
    (("console/web/scan-map.js", "console/server/test_scan_session.py", "tests/scan_map.test.mjs",
      "tests/system/scan_monitor_browser.cjs"), ("ui", "observations", "console-missions", "rover-commissioning", "plugin-isolation")),
    (("edge_contracts/occupancy_windows.py", "exploration/checkpoint.py",
      "exploration/survey_floor.py", "exploration/scan_store.py", "tests/test_scan_store.py",
      "capabilities/hardware-autonomy/releases/floor-survey-v3/*",
      "tests/test_survey_floor.py", "tests/system/floor_pose_epoch.py"),
     ("board", "observations", "planner", "ui", "campus-world", "rover-commissioning")),
    (("client/field_plugin_*.py","perception/spatial_facts/authored_screen.py",
      "tests/test_field_plugin_*.py","tests/test_authored_screen.py","tests/system/field_author_*.py"),
     ("planner","plugin-isolation")),
    (("collab_eval/*", "console/server/collab_eval_api.py",
      "console/web/collab-eval-workbench.js", "console/web/collab-eval-workbench.css",
      "tests/test_collab_eval_plugin.py", "tests/console_collab_eval_workbench.test.mjs",
      "tests/system/collab_eval_browser_e2e.py", "tests/system/collab_eval_browser_driver.mjs",
      "tests/system/las_collab_eval_sim_experiment.py"),
     (R, "observations", "ui", "plugin-isolation", "board")),
    (("analysis/*","tests/test_offline_analysis.py","tests/test_conformance.py"), (R,)),
    (("tests/test_plugin_conformance.py","tests/fixtures/plugin-conformance/*"), ("board",)),
    (("agent/skill_workflows.py", "plugins/skills/*", "tests/test_skill_workflows.py",
      "skill_consolidator/*", "tests/test_sdd100_*.py",
      "tests/test_autonomous_sim_fault_suite.py"),
     ("planner", "agent-contracts", "rover-commissioning", "campus-world")),
    (("agent/facts_server.py",), ("observations","board","ui")),
    (("tests/test_console_facts.py",), ("observations",)),
    (("tests/test_capability_catalog.py", "tests/test_status_plugin.py"), ("agent-contracts",)),
    (("compose/body-runtime.yaml", "sim/body-bridge.yaml", "tests/system/body_runtime*.py"), ("motion-world",)),
    (("edge_contracts/*",), STAGES),
    (("navigation/ackermann_planner.py", "compose/nav2-planner-readonly.yaml",
      "docker/Dockerfile.nav2-planner", "capabilities/nav2-planner/*", "capabilities/nav2-planner/**/*",
      "tests/test_sdd097_nav2_roam_fusion.py", "tests/system/nav2_roam_paired_acceptance.py"),
     ("planner", "board", "plugin-isolation", "campus-world", "rover-commissioning")),
    (("navigation/grid_corridor.py", "tests/test_semantic_costmap.py"), ("planner","motion-world","ui","campus-world","rover-commissioning")),
    (("calibration/intrinsic_*.py", "tests/system/gazebo_joint_calibration.py", "tests/system/intrinsic_board_operator.py",
      "tests/fixtures/fixed-rover-geometry.xacro", "tests/test_fixed_rover_geometry.py",
      "tests/system/fixed_rover_*.py", "tests/system/fixed_rover_browser.cjs", "tests/system/fixed_rover_timelapse.cjs"),
     ("planner","board","observations","ui","motion-world")),
    (("navigation/target_tracking.py", "navigation/view_motion_*.py", "navigation/lingao_perimeter_bridge.py",
      "calibration/tracking_source.py", "calibration/view_coverage.py", "calibration/board_deficit.py",
      "tests/test_view_motion_site.py", "tests/test_lingao_autonomous_calibration.py",
      "tests/system/fixed_motion_witness.py", "tests/system/fixed_view_coverage.py"),
     ("planner","board","observations","ui","motion-world","rover-commissioning")),
    (("navigation/*.py", "perception/spatial_facts/*.py", "scripts/prepare_navigation.py",
      "scripts/prepare_perception_site.py", "examples/stationary-perception/*", "compose/stationary-perception.yaml",
      "examples/object-perception/*", "compose/object-perception.yaml", "scripts/run_object_model_isolated.sh",
      "scripts/navigation_odometry_bench.py", "compose/navigation-*.yaml",
      "tests/test_navigation_pack.py"), ("planner", "observations", "board", "plugin-isolation")),
    (("tests/test_navigation_planner.py", "tests/test_navigation_physical.py", "tests/test_spatial_facts.py",
      "tests/test_spatial_gateway.py"),
     ("planner", "board")),
    (("tests/test_spatial_image_capture.py", "tests/test_livox_capture.py", "tests/test_stationary_odom.py",
      "tests/test_stationary_fusion.py", "tests/test_visual_grounding.py", "tests/test_perception_server.py",
      "tests/test_object_grounding.py", "tests/test_object_site.py", "tests/test_direct_target_demo.py", "task_recorder/direct_target_demo.py",
      "tests/test_perception_site.py", "task_recorder/spatial_capture.py", "tests/test_spatial_capture_archive.py",
      "task_recorder/review_media.py", "task_recorder/evolution_live.py", "task_recorder/sensor_review.py", "tests/test_sensor_review.py",
      "task_recorder/fusion_review.py", "tests/test_fusion_review.py", "task_recorder/target_review.py",
      "tests/test_target_review.py", "scripts/verify_perception_candidate.py", "tests/test_verify_perception_candidate.py",
      "tests/test_soft_projection_evolution.py", "scripts/evolve_read_projection.py",
      "scripts/evolve_read_projection.sh", "tests/test_evolve_read_projection.py"),
     ("planner", "board")),
    (("client/soft_projection_evolution.py",), ("planner", "observations", "agent-faults", "board")),
    (("tests/test_reference_utterances.py",), ("planner",)),
    (("tests/system/navigation_recording_check.py",), ("board",)),
    (("tests/test_package_boundaries.py","tests/test_kernel.py","tests/test_task_pause_resume.py"), (R,)),
    (("tests/test_task_presentation.py",), ("planner","ui")),
    (("tests/system/orin_deployment_contract.py",), (R,"board")),
    (("agent/kernel/feedback_admission.py",), (*AGENT,"observations","board","plugin-isolation","rover-commissioning")),
    (("agent/kernel/*",), (*AGENT,"observations","board","plugin-isolation")),
    (("agent/site_pack.py","profiles/*.json","capabilities/*/pack.json","scripts/robot-plugins.sh",
      "scripts/check_board_plugins.py","compose/soft-runtime-hardware.yaml"), ("planner","board","plugin-isolation")),
    (("tests/test_site_pack.py","tests/test_board_plugins.py","tests/system/board_pack_acceptance.py",
      "tests/system/deploy_projection.py"), ("board",)),
    (("agent/physical_*.py","agent/plugin_tracks.py","scripts/prepare_physical_camera.py","perception/camera/physical*.py",
      "compose/physical-camera*.yaml","tests/system/physical_camera*.py"), (*AGENT,"observations","board","plugin-isolation")),
    (("tests/test_physical_*.py","tests/test_plugin_tracks.py"), ("planner","plugin-isolation")),
    (("tests/system/model_readiness.py","tests/test_model_readiness.py"), ("planner","agent-faults","model","board")),
    (("tests/test_plugin_tracks_metrics.py",), ("planner","places","resilience","agent-faults")),
    (("tests/system/plugin_tracks_metrics.py","tests/fixtures/plugin-tracks/frozen-missions.json"),
     ("places","resilience","agent-faults")),
    (("agent/soft_*.py","agent/v2_registry.py","agent/plugin_descriptor.py","compose/soft-runtime.yaml",
      "scripts/prepare_soft_pilots.py","console/server/session_service.py"), (*AGENT,"observations","board","plugin-isolation")),
    (("tests/test_soft_*.py","tests/test_v2_registry.py","tests/test_plugin_descriptor.py",
      "tests/fixtures/plugin-tracks/*"), ("planner",)),
    (("tests/system/soft_runtime_acceptance.py",), ("plugin-isolation",)),
    (("tests/system/recording_board_smoke.py","scripts/package_robot.py"), ("board",)),
    (("task_recorder/global_map.py","task_recorder/live_map.*","task_recorder/service.py",
      "tests/test_live_exploration_map.py","tests/test_recording_global_map.py"), ("board","campus-world")),
    (("exploration/map_artifact.py",), ("board","campus-world","rover-commissioning")),
    (("exploration/frontier.py","exploration/survey_strategy.py"), ("planner","board","campus-world","rover-commissioning")),
    (("task_recorder/map_view.py","task_recorder/map-view.html","tests/test_recording_map_view.py",
      "tests/system/recording_map_acceptance.py","tests/system/recording_map_browser.py",
      "tests/system/recorder_campus_binding.py","tests/system/recording_camera_fixture.py"), ("campus-world",)),
    (("task_recorder/collect.py","task_recorder/ros_source.py","compose/task-recorder.yaml",
      "scripts/record-task.*","tests/test_task_recording_source.py","tests/test_recorder_cli.py"), ("board","campus-world")),
    (("task_recorder/promo_studio.py","task_recorder/promo_director.cjs",
      "compose/task-recorder-promo.yaml"), ("planner","board","ui","campus-world")),
    (("task_recorder/render.py","task_recorder/showcase.py",
      "compose/task-recorder-campus.yaml","tests/test_recording_trace_view.py"), ("campus-world",)),
    (("task_recorder/*",), ("board",)),
    (("compose/task-recorder*.yaml","tests/test_recorder*.py","tests/test_promo_recorder.py",
      "tests/test_task_record*.py","tests/test_recording_trace_view.py","tests/system/recorder*","tests/system/task_recorder*"),(R,)),
    (("tests/system/record_unknown_campus.py","tests/system/unknown_campus*",
      "tests/system/campus_survey*","tests/system/campus_revisit.py",
      "tests/test_campus_survey_worker.py","tests/test_campus_revisit.py"),(R,"campus-world")),
    (("tests/test_mission_recording.py",), ("rover-commissioning",)),
    (("tests/system/commission_recording.py", "tests/system/long_mission_world.py",
      "tests/system/record_long_mission.py", "tests/system/render_rover_video.py", "tests/system/mission_watch_page.py"),
     (R,)),
    (("scripts/release_robot.py", "tests/test_robot_release.py", "docker/Dockerfile.orin-runtime",
      "scripts/orin_oci_release.py", "scripts/orin_site_deploy.sh"), (R,"board")),
    (("compose/livox-driver.yaml", "tests/test_livox_startup_quality.py"), ("board","observations","ui")),
    (("compose/calibration-*.yaml", "calibration/board_*.py", "calibration/station/recognizers/*",
      "calibration/station/tools/*", "calibration/station/plugins/*", "calibration/station/feedback.json",
      "perception/target_detection.py", "perception/target_providers.py", "tests/system/calibration_*.py", "tests/system/calibration_board_browser.cjs",
      "calibration/clock_*.py", "calibration/time_*.py", "calibration/hardware_profile.py",
      "calibration/method_provider.py", "calibration/method_release.py", "tests/test_calibration_method_*.py",
      "scripts/calibration_station.py", "tests/test_calibration_station_cli.py",
      "calibration/camera_geometry.py", "calibration/station/hardware-clock.example.json",
      "perception/color_marker.py", "tests/test_time_*.py", "tests/test_calibration_ingress.py",
      "tests/test_board_*.py", "tests/test_feedback_planner.py", "tests/test_feedback_admission.py",
      "tests/test_planar_pose.py", "tests/test_camera_stream_model.py", "tests/test_capture_views.py",
      "tests/test_semantic_scene.py", "calibration/view_planner.py", "docker/Dockerfile.board-calibration",
      "docker/Dockerfile.calibration-observer", "docker/calibration-entrypoint.sh"),
     ("planner","board","observations","plugin-isolation","ui","rover-commissioning")),
    (("scripts/robot.sh", "calibration/ros_capture.py", "calibration/targets.py", "calibration/station/*",
      "tests/test_factory_targets.py", "tests/system/factory_ros_capture.py"), ("board",)),
    (("calibration/*", "tests/test_factory_calibration.py"), ("board","rover-commissioning")),
    (("scene/campus_large/navigation/observations.launch.py",), ("observations","motion-world","ui","campus-world","rover-commissioning")),
    (("exploration/public_scope*.py", "compose/lingao-survey-vision.yaml","tests/test_public_scope.py",
      "tests/system/public_scope_ros.py","tests/fixtures/indoor-scope-jpeg.b64","model_provider/indoor_vision.py",
      "capabilities/hardware-autonomy/releases/floor-survey-v3/runtime/indoor.public-scope.json"),
     ("planner","model","observations","plugin-isolation","rover-commissioning")),
    (("exploration/survey_*.py", "exploration/corridor_review.py", "scene/campus_large/navigation/*",
      "tests/test_survey_*.py", "console/server/exploration_mission.py", "console/web/exploration-mission.*",
      "console/web/exploration-local.js", "console/web/exploration-campus.js", "console/server/campus_atlas.py",
      "perception/map3d/web/*.js", "tests/system/campus_navigation_recording.cjs",
      "tests/system/campus_map_camera.cjs"), ("planner", "ui", "campus-world", "rover-commissioning")),
    (("exploration/*", "tests/test_exploration_frontier.py", "tests/system/commission_exploration.py"),
     ("rover-commissioning",)),
    (("scripts/lingao_control/vehicle-web-remote-20261031.patch", "tests/system/lingao_remote_recovery.py",
      "tests/system/lingao_guard_rearm.py"),
     ("board", "rover-commissioning")),
    (("perception/sensor_health/*","compose/sensor-health.yaml","tests/system/sensor_health_acceptance.py",
      "tests/system/sensor_health_restart.py","tests/test_sensor_incidents.py"),
     ("plugin-isolation",)),
    (("tests/system/known_map_acceptance.py", "tests/system/known_map_site.py", "tests/system/known_map_browser.mjs",
      "tests/system/known_map_chromium.mjs", "tests/system/known_map_cdp_driver.mjs", "tests/system/chromium_cdp.mjs",
      "tests/system/field_browser_tasks.py", "tests/system/field_console_site.py",
      "tests/system/prelaunch_field_las_site.py", "tests/system/prelaunch_field_browser.mjs"),
     ("planner", "agent-contracts", "core", "motion-world", "ui", "rover-commissioning")),
    (("tests/system/sdd090_native_intents.py","tests/fixtures/sdd090-route-questions.json",
      "tests/fixtures/sdd090-navigation-admission.json"), ("planner", "core", "board")),
    (("tests/test_map_texture_pack.py","tests/system/campus_texture_browser.mjs"),("plugin-isolation","campus-world")),
    (("console/web/campus-mission.*","console/server/campus_planning.py","tests/system/campus_mission_browser.cjs",
      "navigation/local_preview.py","tests/test_local_preview.py"), ("planner","ui","campus-world")),
    (("compose/campus-dynamic.yaml","scripts/campus-navigation.ps1","compose/campus-core.yaml","scripts/campus-core.ps1",
      "compose/campus-long-horizon.yaml","tests/test_campus_long_horizon.py",
      "docker/Dockerfile.campus-lidar",
      "tests/system/campus_lidar_calibration.py","tests/system/campus_dynamic_*.py",
      "tests/system/campus_semantic_browser.cjs","tests/system/campus_semantic_witness.py","tests/system/campus_truth_geometry.py",
      "scene/campus_large/teaching-navigation.json"), ("planner","motion-world","ui","campus-world")),
    (("scene/campus_large/*","compose/campus.yaml","tests/system/campus_*.py","tests/test_campus_*.py",
      "tests/system/field_sensor_task.py","tests/system/field_observation_soak.py"),
     ("campus-world",)),
    (("perception/map3d/web/*","perception/map3d/texture.py","perception/map3d/provider.py"),
     ("planner","observations","board","plugin-isolation","campus-world")),
    (("perception/livo_map_builder.py", "perception/slam_map_builder.py",
      "perception/rtk_livo_bridge.py", "perception/slam_gnss_bridge.py",
      "perception/tracking_gnss.py", "tests/test_vehicle_tracking_gnss.py",
      "edge_contracts/gnss_relocalization.py", "edge_contracts/gnss_enu.py",
      "perception/manual_hd_map.py", "perception/las_field_importer.py",
      "scripts/embedded_control_plane.py", "compose/orin-nx-embedded.yaml",
      "compose/emulate-rk3588.yaml",
      "compose/campus-fastlivo2-rtk.yaml", "tests/test_fastlivo2_rtk_fusion.py",
      "tests/test_outdoor_gnss_relocalization.py", "tests/system/outdoor_reloc_end_to_end_sim.py",
      "tests/test_orin_nx_consolidation_and_las_field.py", "tests/test_sdd085_edge_consolidation.py",
      "tests/test_sdd090_offline_field_autonomy.py", "tests/test_sdd094_optimizations.py",
      "tests/test_sdd095_prelaunch_hardening.py",
      "tests/test_orin_prelaunch_rectification.py", "scripts/orin_nx_board_benchmark.py",
      "tests/system/real_field_las_orin_nx_sim.py",
      "tests/test_outdoor_resource_accounting.py",
      "navigation/topological_patrol.py", "compose/campus-llm-patrol.yaml",
      "tests/test_topological_patrol.py",
      "ros_adapter/*", "ros_adapter/**/*",
      "frontier_harness/*", "frontier_harness/**/*",
      "agent/cloud_escalation.py",
      "compose/ros-adapter-wheeled.yaml", "compose/calibration-ros-adapter.yaml",
      "compose/hardware-autonomy.yaml", "capabilities/hardware-autonomy/*", "capabilities/hardware-autonomy/**/*",
      "compose/frontier-brain.yaml", "capabilities/frontier-brain/*", "capabilities/frontier-brain/**/*",
      "tests/test_ros_control_adapter.py", "tests/test_fast_livo2_pose.py", "tests/test_end_to_end_autonomy_loop.py",
      "perception/sim_lingao_twin.py", "tests/test_bringup_selftest.py", "tests/test_cockpit_and_local_fusion.py",
      "tests/test_hardware_autonomy_readiness.py", "tests/test_frontier_brain_and_direct_control.py",
      "compose/lingao-survey-body.yaml", "tests/test_survey_native_guard.py", "tests/system/survey_native_guard.py"),
     ("planner", "observations", "board", "ui", "campus-world", "rover-commissioning")),
    (("perception/map3d/*", "perception/sim_station.py", "map-inputs/*", "tests/test_map3d_ros.py", "tests/test_map3d.py", "tests/test_lidar_inputs_ros.py",
      "perception/camera/*", "compose/camera*.yaml", "perception/rgbd/*", "compose/rgbd*.yaml", "tests/test_rgbd.py"),
     ("planner", "observations", "board", "plugin-isolation")),
    (("model_provider/*", "compose/model-provider*.yaml", "tests/test_planner_model_selection.py"),
     ("planner", "model", "plugin-isolation")),
    (("tests/map_planar.test.mjs", "tests/map_spatial.test.mjs", "tests/system/map_model_isolation.py", "tests/system/map3d_browser.mjs", "tests/system/camera_acceptance.py",
      "tests/system/sensor_plugin_isolation.py", "tests/system/rgbd_acceptance.py", "tests/system/rgbd_browser.mjs"),
     ("plugin-isolation",)),
    (("console/web/calibration-map.js", "tests/test_semantic_map_workbench.py", "tests/map_semantic_workbench.test.mjs"),
     ("planner", "ui", "campus-world", "rover-commissioning", "plugin-isolation")),
    (("console/web/plugin-host.js", "console/web/plugins/*", "console/web/view-plugins.js",
      "console/web/view-plugins/*", "tests/console_plugin_host.test.mjs"), ("ui", "plugin-isolation")),
    (("console/web/app.js", "console/web/index.html", "console/web/cockpit.js", "console/web/map.js",
      "console/web/cockpit-semantics.js", "console/web/monitor-roam-atlas.js", "console/web/lingao-urdf-model.js",
      "console/web/review.js", "console/web/sessions.js", "console/web/interaction-center.js",
      "console/web/calibration.js", "console/web/calibration-live.js", "console/web/calibration-preflight.js",
      "console/web/calibration-motion.js", "console/web/calibration-studio.js",
      "tests/system/review_browser.mjs", "tests/system/session_browser.mjs"),
     ("ui", "plugin-isolation", "console-missions", "places")),
    (("agent/series_tools.py",), (*AGENT,"observations","board")),
    (("agent/numeric_*", "agent/read_operators.py", "profiles/region-operator-contracts.json",
      "compose/perception-operators.yaml", "compose/autonomous-read.yaml", "capabilities/perception-operators/*",
      "compose/frame-query.yaml", "capabilities/perception-queries/*"), ("planner","agent-contracts","board")),
    (("tests/test_numeric_program.py", "tests/test_region_operator_service.py", "tests/test_frame_query.py"), ("planner",)),
    (("client/plugin_design_watch.py","client/design_contracts.py","client/plugin_design.py",
      "client/software_author_watch.py","client/bounded_http.py","contracts/design/*"),
     ("planner","observations","agent-faults","board")),
    (("client/software_provider.py","client/software_release.py","examples/software-provider/*"), ("planner","agent-faults")),
    (("client/watchdog.py",), ("planner","observations","board")),
    (("tests/test_plugin_design.py","tests/test_plugin_design_watch.py","tests/test_software_author_watch.py",
      "tests/test_series_tools.py","tests/test_watchdog.py","tests/test_software_provider.py"), ("planner",)),
    (("tests/system/watchdog_acceptance.py",), ("observations",)),
    (("tests/system/watchdog_mounts.py","tests/system/evolution_mounts.py"), ("observations","board")),
    (("tests/system/event_backlog_probe.py",), ("observations",)),
    (("tests/system/software_provider_acceptance.py","tests/system/software_author_fixture.py"), ("agent-faults",)),
    (("tests/system/series_author_acceptance.py","tests/system/plugin_design_acceptance.py"), ("agent-faults",)),
    (("sessions_plugin/*", "client/register_session.py"), ("planner","observations","ui","console-missions","board")),
    (("tests/system/session_plugin_acceptance.py",), ("ui","console-missions","places")),
    (("evidence/*", "client/register_evidence.py"), ("planner","observations","ui","console-missions","board")),
    (("tests/system/session_evidence_acceptance.py", "tests/system/session_browser.mjs"), ("ui","console-missions","places")),
    (("tests/system/evidence_model_acceptance.py",), ("model","ui","places")),
    (("agent/plugin_manager.py", "client/plugin_manager_watch.py","policies/plugin-recovery.json"),
     ("planner","observations","agent-faults","board")),
    (("tests/test_plugin_manager.py","tests/test_plugin_manager_watch.py"), ("planner",)),
    (("tests/system/plugin_manager_acceptance.py",), ("agent-faults",)),
    (("agent/module_journal.py",), (*AGENT,"observations","board","rover-commissioning")),
    (("agent/runtime_plugins.py", "plugins/runtime/*.json", "contracts/verification-policy.json"),
     (*AGENT,"observations","board")),
    (("tests/test_module_journal.py","tests/test_author_eventbus.py"), ("planner",)),
    (("tests/system/module_bus_acceptance.py","tests/system/author_bus_acceptance.py"), ("observations",)),
    (("examples/result-verifiers/*",), ("planner","agent-contracts","agent-faults")),
    (("tests/system/runtime_plugin_acceptance.py", "tests/system/runtime_plugin_fixture.py"), ("agent-faults",)),
    (("tests/agent_verification_contract.py",), ("agent-contracts",)),
    (("tests/test_runtime_plugins.py",), ("planner",)),
    (("agent/derived_tools.py","plugins/derived/*.json"), (*AGENT,"board")),
    (("agent/author_tool.py",), ("planner","agent-faults","observations")),
    (("tests/test_derived_tools.py","tests/test_author_tool.py"), ("planner",)),
    (("tests/system/verify_sample_provider.py","tests/system/provider_contract.py","examples/timestamp-audit/*",
      "examples/derived-speed/*"), ("planner","agent-faults")),
    (("tests/test_plugin_author_watch.py",), ("planner",)),
    (("client/plugin_author_watch.py",), ("planner","observations")),
    (("tests/system/derived_tool_acceptance.py",), ("agent-faults",)),
    (("agent/contracts.json", "contracts/*.json"), ("planner","agent-contracts","agent-faults","model")),
    (("agent/service.py",), (*AGENT,"observations","board")),
    (("agent/planning.py", "agent/planning_intents.py", "agent/tracing.py"), (*AGENT,"board")),
    (("agent/*.py", "plugins/*.json", "tests/agent*_contract.py"), AGENT),
    (("scene/plugins/*.json",), (*SCENE, "planner", "agent-faults", "ui", "model")),
    (("scene/start_world.py", "scene/campus.json", "scene/layout.py"), (*SCENE,"core","motion-world","ui","clock-reset")),
    (("scene/provider.py",), (*SCENE,"clock-reset")),
    (("scene/*",), SCENE),
    (("perception/node.py",), (*OBS,"board","rover-commissioning")),
    (("console/server/*", "perception/*", "observations/*.json"), (*OBS,"board")),
    (("console/web/i18n.js", "console/web/i18n/*", "scripts/i18n_scan.mjs", "scripts/i18n_build.mjs",
      "tests/console_i18n.test.mjs"), ("ui", "console-missions", "plugin-isolation")),
    (("console/web/review.*","tests/system/review_browser.mjs"), ("ui","console-missions","places")),
    (("console/web/*", "tests/system/console_browser.mjs", "tests/map_console_scan.test.mjs",
      "tests/cockpit_semantics.test.mjs", "tests/human_interaction.test.mjs", "tests/calibration_studio.test.mjs",
      "tests/console_task_dialog.test.mjs", "tests/console_motion_and_atlas.test.mjs",
      "tests/console_staleness_and_concurrency.test.mjs",
      "tests/console_task_result_workbench.test.mjs"), ("ui","console-missions")),
    (("console/web/theme.css", "console/web/theme.js", "scripts/console_theme_tokens.py",
      "scripts/console_theme_screenshots.mjs", "scripts/console_theme_probe.js",
      "tests/test_console_theme.py"), ("ui",)),
    (("tests/test_cockpit_colored_cloud.py", "tests/test_cockpit_semantics.py",
      "tests/test_human_interaction.py"), (*OBS, "board")),
    (("compose/desktop-monitor.yaml", "tests/system/lingao_lidar_color_scene.py",
      "tests/system/lingao_lidar_color_acceptance.py"), OBS),
    (("client/event_sink.py",), ("planner","observations","agent-faults","board")),
    (("sim/bridge.yaml","sim/witness.yaml","sim/world.sdf"), (*MOTION,*OBS,"rover-commissioning")),
    (("src/edge_core/*",), (*MOTION,"board","rover-commissioning")),
    (("src/edge_gateway/*", "src/edge_gateway/**/*"), (*MOTION,"rover-commissioning")),
    (("src/edge_perception_cpp/*", "src/edge_perception_cpp/**/*"), (*OBS,"board","rover-commissioning")),
    (("perception/mid360_cloud_processor.py",), (*OBS,"board")),
    (("compose/ollama-hardware.yaml",), ("model","board")),
    (("sim/*",), MOTION),
    (("compose.hardware.yaml",".dockerignore","compose/hardware-observe.yaml","client/hardware_preflight.py","tests/test_board_preflight.py",
      "tests/system/board_smoke.py","tests/system/realsense_board.py","tests/system/navigation_contract.py"), ("board",)),
    (("tests/planning_contract.py","tests/test_autonomous_read.py","tests/test_read_operators.py"), ("planner",)),
    (("tests/test_scene*","tests/semantic_acceptance.py","tests/scene_*acceptance.py","tests/system/scene_binding_acceptance.py"), SCENE),
    (("tests/system/motion_faults.py",), ("motion-sensors","motion-world")),
    (("tests/verify.py","tests/stop_witness.py","tests/export_ledger.py","scripts/verify.ps1"), ("core",)),
    (("tests/system/agent_faults.py","tests/system/lifecycle_acceptance.py"), ("agent-faults",)),
    (("tests/console_resilience.py",), ("resilience",)),
    (("tests/console_acceptance.py",), ("console-missions",)),
    (("tests/system/clock_reset_acceptance.py",), ("clock-reset",)),
    (("tests/model_trace_acceptance.py",), ("agent-contracts","model")),
    # Public LAS/mission checks run in repository. Project Pages covers the rendered views.
    (("tests/test_sdd122*.py",), (R,)),
    (("tests/site_contract.mjs", "tests/site_archive_contract.mjs", "tests/site_explore_contract.mjs",
      "tests/site_explore_route.mjs", "tests/site_harness_contract.mjs", "tests/site_*.cjs",
      "tests/site_missions_contract.mjs", "tests/site_atlas_contract.mjs", "tests/site_survey_contract.mjs",
      "tests/site_i18n_contract.mjs",
      ".github/workflows/project-pages.yml", "docs/site-src/*", "docs/assets/showcase/*"), (R,)),
    (("tests/repository_contract.py","tests/document_contract.py","scripts/check_*.py",
      "scripts/publish_wiki.py",".github/copilot-instructions.md",".github/CODEOWNERS",
      ".github/rulesets/*.json"), (R,)),
]


def changed_paths(base, root):
    ancestor = subprocess.check_output(["git","merge-base",base,"HEAD"],cwd=root,text=True).strip()
    def paths(*args):
        return set(subprocess.check_output(["git", *args], cwd=root).decode().strip("\0").split("\0")) - {""}
    return sorted(paths("diff","--no-renames","--name-only","-z",ancestor,"--") |
                  paths("ls-files","--others","--exclude-standard","-z"))


def selection(files=None):
    if files is None:
        return list(STAGES), {"*":"full"}
    chosen = {R}
    reasons = {}
    for name in files:
        # Documentation data and archive samples have their own evidence check.
        if (name.startswith(("docs/", "artifacts/")) or name in ("README.md","CONTRIBUTING.md","AGENTS.md","CHANGELOG.md")
            or name.endswith("/README.md")):
            reasons[name] = [R]
            continue
        stages = next((group for patterns,group in RULES
                       if any(fnmatch.fnmatchcase(name,p) for p in patterns)), STAGES)
        chosen.update(stages)
        reasons[name] = list(stages)
    # Browser and evidence acceptance consume successful and blocked Gazebo tasks.
    # Include their fixture producers even when only web/query code changed.
    if "ui" in chosen:
        chosen.update(("console-missions", "places"))
    return [stage for stage in STAGES if stage in chosen], reasons


class TestSelection(unittest.TestCase):
    def test_experiment_release_consumers(self):
        for name in ("scripts/sdd199_experiment_release.py",
                     "tests/test_sdd199_experiment_release.py"):
            self.assertEqual(selection([name])[0], list(STAGES), name)

    def test_isolated_mission_study(self):
        for path in ("research/trek-194/tests/system/sdd194_evidence.py",
                     "research/trek-194/agent/kernel/worker.py",
                     "research/trek-194/docs/evidence/sdd194/D3.json.gz",
                     "tests/test_trek194_offline.py"):
            self.assertEqual(selection([path])[0], [R], path)
        self.assertIn("planner", selection(["agent/kernel/worker.py"])[0])

    def test_orin_qwen_consumers(self):
        for path in ("compose/emulate-orin-nx.yaml", "scripts/import-qwen.ps1",
                     "tests/test_sdd191_qwen_orin.py", "tests/system/orin_qwen_probe.py",
                     "tests/test_sdd192_llama.py", "tests/system/orin_llama_compare.py",
                     "model_provider/llamacpp/orin.sh", "model_provider/llamacpp/routes.json"):
            stages, _ = selection([path])
            self.assertTrue({R, "planner", "agent-contracts", "model", "board", "plugin-isolation"} <= set(stages), path)

    def test_known_map_acceptance_consumers(self):
        for path in ("tests/system/orin_deployment_contract.py", "compose/orin-nx-embedded.yaml"):
            self.assertTrue({"repository","board"} <= set(selection([path])[0]))
        self.assertTrue({"planner","ui"} <= set(selection(["tests/test_task_presentation.py"])[0]))
        for filename in ("known_map_acceptance.py", "known_map_site.py", "known_map_browser.mjs", "known_map_chromium.mjs",
                         "known_map_cdp_driver.mjs", "chromium_cdp.mjs",
                         "field_browser_tasks.py", "field_console_site.py",
                         "prelaunch_field_las_site.py", "prelaunch_field_browser.mjs"):
            stages, _ = selection(["tests/system/"+filename])
            self.assertTrue({"planner", "agent-contracts", "core", "motion-world", "console-missions",
                             "places", "ui", "rover-commissioning"} <= set(stages))
        self.assertTrue({"planner", "core", "board"} <= set(selection(["tests/system/sdd090_native_intents.py"])[0]))
        self.assertTrue({"planner", "core", "board"} <= set(selection(["tests/fixtures/sdd090-route-questions.json"])[0]))
        self.assertTrue({"planner", "core", "board"} <= set(selection(["tests/fixtures/sdd090-navigation-admission.json"])[0]))

    def test_project_pages_do_not_require_robot_fixtures(self):
        for path in ("docs/site/index.html","docs/site/player/index.html","docs/evidence/sdd119/mission-windows.csv",
                     "docs/site/study.js","docs/site/trek-map.js","docs/site-src/cover.cjs",
                     "docs/site-src/player/field_route.py","docs/site-src/player/mission.py",
                     "tests/site_missions_contract.mjs","tests/site_missions.cjs","tests/site_atlas_contract.mjs","tests/site_atlas.cjs",
                     "tests/site_survey_contract.mjs","tests/site_survey.cjs","docs/site/survey/cloud.bin",
                     "docs/site/survey/trace.bin","docs/evidence/sdd143/summary.json","docs/evidence/sdd142/summary.json",
                     "docs/site/missions/cloud.bin","docs/site/atlas/indoor.bin","docs/evidence/sdd141/media.json",
                     "tests/site_harness_contract.mjs","tests/site_harness.cjs","docs/site-src/harness/export.py",
                     "docs/site/harness.html","docs/site/harness.js","docs/site/harness.css","docs/site/harness-data.js",
                     "tests/site_explore.cjs","tests/site_explore_contract.mjs","docs/site-src/explore/loader.js",
                     "docs/evidence/sdd133/coverage.json","docs/site-src/explore/reference.js",
                     "tests/site_explore_route.mjs","tests/site_explore_walk.cjs","docs/site-src/explore/route.js",
                     "docs/site-src/explore/walk.js","docs/site-src/explore/build.cjs","docs/site-src/explore/venues.js",
                     "docs/site/explore/index.html","docs/site/explore/explore.js","docs/site/explore/manifest.json",
                     "docs/site/explore/core.bin","docs/site/explore/trees.bin","docs/site/explore/rooms.bin",
                     "docs/site/explore/nav.bin","docs/site/explore/poster.webp","docs/site/explore/explore.css",
                     "docs/evidence/sdd122/route.json","docs/evidence/sdd122/mission.json",
                     "docs/evidence/sdd123/world.json","docs/site-src/player/build.cjs",
                     "docs/evidence/sdd126/overview.bin", "docs/evidence/sdd126/terrain.webp",
                     "docs/evidence/sdd126/frustum.json",
                     "docs/evidence/sdd126/mission.json",
                     "docs/evidence/sdd124/cloud.bin","docs/evidence/sdd124/cloud.json",
                     "tests/site_home.cjs","tests/site_lab.cjs","tests/site_lab_review.cjs",
                     "docs/site-src/player/rover.js",
                     "tests/test_sdd122_mission.py",
                     "tests/site_contract.mjs","tests/site_archive_contract.mjs","docs/site-src/inspect.cjs",
                     "tests/site_i18n_contract.mjs",
                     "docs/site/lab.html","docs/site/lab-data.js","docs/site-src/lab.cjs",
                     "docs/assets/showcase/orbit.webp",".github/workflows/project-pages.yml"):
            self.assertEqual(selection([path])[0], [R])
        self.assertEqual(selection([".github/workflows/ci.yml"])[0], list(STAGES))

    def test_site_sensor_start_selects_board_and_monitor_consumers(self):
        self.assertIn("board", selection(["scripts/robot.sh"])[0])
        for path in ("compose/livox-driver.yaml", "tests/test_livox_startup_quality.py",
                     "capabilities/hardware-autonomy/releases/livox-1.2.6-transport1/quality.py",
                     "capabilities/hardware-autonomy/releases/lingao-sensor-start-1.0.0/start.sh",
                     "capabilities/hardware-autonomy/releases/lingao-sensor-start-1.0.0/install.sh"):
            selected, reason = selection([path])
            self.assertTrue({R, "board", "observations", "ui"} <= set(selected), path)
            self.assertNotEqual(reason[path], list(STAGES), path)

    def test_scan_session_monitor_selects_spatial_and_console_consumers(self):
        for path in ("console/web/scan-map.js", "console/server/test_scan_session.py", "tests/scan_map.test.mjs",
                     "tests/system/scan_monitor_browser.cjs"):
            self.assertTrue({"ui","observations","console-missions","rover-commissioning"} <= set(selection([path])[0]), path)

    def test_station_direct_workflow_reaches_journal_and_dispatch_contracts(self):
        for path in ("agent/skill_workflows.py", "plugins/skills/autonomous-exploration.skill.json"):
            self.assertIn("agent-contracts", selection([path])[0], path)

    def test_lio_pose_selects_isolated_ros_board_contract(self):
        for path in ("ros_adapter/fast_livo2_pose.py", "tests/test_fast_livo2_pose.py"):
            self.assertIn("board", selection([path])[0], path)

    def test_site_remote_recovery_consumers(self):
        for path in ("scripts/lingao_control/vehicle-web-remote-20261031.patch", "tests/system/lingao_remote_recovery.py",
                     "tests/system/lingao_guard_rearm.py"):
            self.assertEqual(set(selection([path])[0]), {"repository", "board", "rover-commissioning"})

    def test_fixed_station_inputs_select_the_geometry_and_calibration_consumers(self):
        for name in ("tests/fixtures/fixed-rover-geometry.xacro", "tests/test_fixed_rover_geometry.py",
                     "tests/system/fixed_rover_calibration_witness.py", "tests/system/fixed_rover_world.py"):
            self.assertEqual(set(selection([name])[0]),
                             {R, "planner", "board", "observations", "ui", "motion-world", "console-missions", "places"},
                             name)

    def test_guided_calibration_shared_detection(self):
        for path in ("perception/target_detection.py","compose/calibration-board.yaml",
                     "calibration/station/recognizers/checkerboard.json","tests/test_feedback_planner.py",
                     "scripts/calibration_station.py","tests/test_calibration_station_cli.py",
                     "tests/test_semantic_scene.py","agent/kernel/feedback_admission.py","calibration/view_planner.py",
                     "calibration/time_offset.py","calibration/time_pairing.py","calibration/clock_observer.py",
                     "docker/Dockerfile.calibration-observer","calibration/hardware_profile.py",
                     "edge_contracts/calibration_method.py","calibration/method_provider.py","calibration/method_release.py",
                     "tests/test_calibration_method_provider.py","tests/test_calibration_method_release.py",
                     "tests/system/calibration_hot_swap.py"):
            self.assertTrue({"planner","board","observations","plugin-isolation","ui","rover-commissioning"}
                            <= set(selection([path])[0]), path)

    def test_indoor_survey_runs_planner_frontend_and_commissioning(self):
        for path in ("edge_contracts/occupancy_windows.py", "exploration/scan_store.py", "tests/test_scan_store.py",
                     "exploration/checkpoint.py", "exploration/survey_floor.py", "tests/test_survey_floor.py",
                     "capabilities/hardware-autonomy/releases/floor-survey-v3/survey-area.json",
                     "tests/system/floor_pose_epoch.py"):
            self.assertTrue({"board", "observations", "planner", "ui", "campus-world", "rover-commissioning"}
                            <= set(selection([path])[0]), path)
        for path in ("exploration/survey_session.py", "scene/campus_large/navigation/runtime/sdd058.route.json",
                     "console/server/exploration_mission.py", "tests/system/campus_navigation_recording.cjs",
                     "tests/system/campus_map_camera.cjs", "console/web/exploration-local.js",
                     "console/web/exploration-campus.js", "console/server/campus_atlas.py", "perception/map3d/web/spatial.js"):
            self.assertTrue({R,"planner","ui","campus-world","rover-commissioning"} <= set(selection([path])[0]), path)
        for path in ("compose/campus-dynamic.yaml", "compose/campus-core.yaml", "scripts/campus-core.ps1",
                     "compose/campus-long-horizon.yaml", "tests/test_campus_long_horizon.py",
                     "perception/livo_map_builder.py", "perception/slam_map_builder.py",
                     "perception/rtk_livo_bridge.py", "perception/slam_gnss_bridge.py",
                     "perception/tracking_gnss.py","tests/test_vehicle_tracking_gnss.py",
                     "edge_contracts/gnss_relocalization.py","edge_contracts/gnss_enu.py",
                     "compose/campus-fastlivo2-rtk.yaml", "tests/test_fastlivo2_rtk_fusion.py",
                     "scene/campus_large/navigation/observations.launch.py", "tests/system/campus_truth_geometry.py",
                     "docker/Dockerfile.campus-lidar", "tests/system/campus_lidar_calibration.py",
                     "tests/system/campus_semantic_browser.cjs", "tests/system/campus_semantic_witness.py"):
            self.assertTrue({R,"ui","campus-world"} <= set(selection([path])[0]), path)

    def test_field_author_and_replay_reach_planning_and_admission_checks(self):
        for path in ("client/field_plugin_watch.py","tests/system/field_author_repair.py"):
            self.assertTrue({"planner","plugin-isolation"} <= set(selection([path])[0]))

    def test_navigation_route_observation_and_body_consumers(self):
        for path in ("navigation/planner.py", "navigation/route_service.py", "perception/spatial_facts/gateway.py",
                     "scripts/prepare_navigation.py", "scripts/navigation_odometry_bench.py",
                     "compose/navigation-camera-info.yaml", "compose/navigation-readonly.yaml", "tests/test_navigation_pack.py",
                     "scripts/prepare_perception_site.py", "examples/stationary-perception/jetson-rover.json",
                     "compose/stationary-perception.yaml", "examples/object-perception/jetson-rover.json",
                     "compose/object-perception.yaml", "scripts/run_object_model_isolated.sh"):
            self.assertEqual(selection([path])[0], [R, "planner", "observations", "board", "plugin-isolation"], path)
        for path in ("tests/test_navigation_planner.py", "tests/test_navigation_physical.py", "tests/test_spatial_facts.py",
                     "tests/test_spatial_gateway.py"):
            self.assertEqual(selection([path])[0], [R, "planner", "board"], path)
        for path in ("edge_contracts/navigation.py", "edge_contracts/spatial_facts.py", "edge_contracts/occupancy.py"):
            self.assertEqual(selection([path])[0], list(STAGES), path)
        for path in ("agent/physical_navigation.py", "agent/kernel/catalog.py"):
            self.assertTrue({"planner", "board", "plugin-isolation"} <= set(selection([path])[0]), path)
        self.assertEqual(selection(["tests/test_reference_utterances.py"])[0], [R, "planner"])
        for file in ("tests/test_spatial_image_capture.py", "tests/test_livox_capture.py", "tests/test_stationary_odom.py",
                     "tests/test_stationary_fusion.py", "tests/test_visual_grounding.py", "tests/test_perception_server.py",
                     "tests/test_object_grounding.py", "tests/test_object_site.py", "tests/test_direct_target_demo.py", "task_recorder/direct_target_demo.py",
                     "tests/test_perception_site.py", "task_recorder/spatial_capture.py", "tests/test_spatial_capture_archive.py",
                     "task_recorder/review_media.py", "task_recorder/evolution_live.py", "task_recorder/sensor_review.py", "tests/test_sensor_review.py",
                     "task_recorder/fusion_review.py", "tests/test_fusion_review.py", "task_recorder/target_review.py",
                     "tests/test_target_review.py", "scripts/verify_perception_candidate.py",
                     "tests/test_verify_perception_candidate.py", "tests/test_soft_projection_evolution.py",
                     "scripts/evolve_read_projection.py", "scripts/evolve_read_projection.sh", "tests/test_evolve_read_projection.py"):
            self.assertEqual(selection([file])[0], [R, "planner", "board"], file)
        self.assertEqual(selection(["client/soft_projection_evolution.py"])[0],
                         [R, "planner", "observations", "agent-faults", "board"])
        self.assertEqual(selection(["tests/system/navigation_recording_check.py"])[0], [R, "board"])

    def test_console_plugin_host_selects_the_ui_consumers(self):
        for path in ("console/web/plugin-host.js", "console/web/plugins/manifest.json",
                     "console/web/view-plugins.js", "tests/console_plugin_host.test.mjs"):
            self.assertIn("ui", selection([path])[0], path)
            self.assertIn("plugin-isolation", selection([path])[0], path)
        for path in ("console/web/app.js", "console/web/index.html", "console/web/cockpit.js",
                     "console/web/map.js", "console/web/calibration.js", "console/web/interaction-center.js",
                     "console/web/monitor-roam-atlas.js", "console/web/scan-map.js",
                     "console/web/calibration-map.js"):
            self.assertIn("ui", selection([path])[0], path)
            self.assertIn("plugin-isolation", selection([path])[0], path)

    def test_console_task_dialog_selects_the_ui_consumers(self):
        for path in ("console/web/app.js", "console/web/app.css", "console/web/index.html",
                     "tests/console_task_dialog.test.mjs"):
            self.assertIn("ui", selection([path])[0], path)

    def test_console_theme_selects_the_ui_consumers(self):
        for path in ("console/web/theme.css", "console/web/theme.js", "scripts/console_theme_tokens.py",
                     "scripts/console_theme_screenshots.mjs", "scripts/console_theme_probe.js",
                     "tests/test_console_theme.py"):
            self.assertIn("ui", selection([path])[0], path)

    def test_console_facts_run_observations(self):
        self.assertEqual(selection(["tests/test_console_facts.py"])[0], [R, "observations"])
        for stage in ("observations","board","ui"):
            self.assertIn(stage, selection(["agent/facts_server.py"])[0])

    def test_status_and_catalog_use_agent_contracts(self):
        for path in ("tests/test_status_plugin.py", "tests/test_capability_catalog.py"):
            self.assertIn("agent-contracts", selection([path])[0])

    def test_body_runtime_exercises_the_motion_world(self):
        for path in ("compose/body-runtime.yaml", "sim/body-bridge.yaml", "tests/system/body_runtime_acceptance.py"):
            self.assertEqual(selection([path])[0], [R, "motion-world"], path)

    def test_contract_package_runs_all_consumers(self):
        self.assertEqual(selection(["edge_contracts/events.py"])[0], list(STAGES))
        self.assertEqual(selection(["tests/test_package_boundaries.py"])[0], [R])
        self.assertEqual(selection(["tests/test_kernel.py"])[0], [R])
        self.assertEqual(set(selection(["agent/kernel/ledger.py"])[0]),
                         {R, *AGENT, "observations", "board", "plugin-isolation"})

    def test_navigation_contract_runs_against_the_board_image(self):
        self.assertEqual(selection(["tests/system/navigation_contract.py"])[0], [R, "board"])
        self.assertIn("board", selection(["src/edge_core/src/core_node.cpp"])[0])
        self.assertIn("board", selection(["src/edge_interfaces/action/NavigateTo.action"])[0])

    def test_offline_analysis_and_provider_conformance(self):
        self.assertEqual(selection(["edge_contracts/conformance.py"])[0], list(STAGES))
        for path in ("analysis/__main__.py", "analysis/examples/expected.json",
                     "tests/test_offline_analysis.py", "tests/test_conformance.py"):
            self.assertEqual(selection([path])[0], [R], path)
        for path in ("task_recorder/manage.py", "tests/test_plugin_conformance.py",
                     "tests/fixtures/plugin-conformance/status.cases.json"):
            self.assertEqual(selection([path])[0], [R,"board"], path)

    def test_packs_run_their_board_consumers(self):
        for path in ("agent/site_pack.py","profiles/bench-camera.json","capabilities/camera/pack.json",
                     "capabilities/perception-objects/pack.json",
                     "scripts/robot-plugins.sh","scripts/check_board_plugins.py","compose/soft-runtime-hardware.yaml"):
            self.assertEqual(selection([path])[0], [R,"planner","board","plugin-isolation"], path)
        for name in ("tests/system/board_pack_acceptance.py","tests/system/deploy_projection.py"):
            self.assertEqual(selection([name])[0], [R,"board"], name)

    def test_cold_model_readiness_runs_its_consumers(self):
        for path in ("tests/system/model_readiness.py","tests/test_model_readiness.py"):
            self.assertEqual(selection([path])[0],[R,"planner","agent-faults","model","board"])

    def test_frozen_mission_witnesses(self):
        self.assertEqual(selection(["tests/test_plugin_tracks_metrics.py"])[0],
                         [R,"planner","agent-faults","resilience","places"])
        for name in ("tests/system/plugin_tracks_metrics.py","tests/fixtures/plugin-tracks/frozen-missions.json"):
            self.assertEqual(set(selection([name])[0]),{R,"places","resilience","agent-faults"})

    def test_physical_capture_consumers(self):
        for path in ("agent/physical_controller.py","agent/plugin_tracks.py","perception/camera/physical.py",
                     "compose/physical-camera.yaml","tests/system/physical_camera_acceptance.py"):
            self.assertIn("board", selection([path])[0])
            self.assertIn("plugin-isolation", selection([path])[0])

    def test_soft_release_consumers(self):
        for path in ("agent/soft_host.py","agent/plugin_descriptor.py","agent/soft_client.py",
                     "agent/v2_registry.py","compose/soft-runtime.yaml","scripts/prepare_soft_pilots.py",
                     "console/server/session_service.py"):
            for consumer in ("planner","observations","agent-contracts","agent-faults","ui","board","plugin-isolation"):
                self.assertIn(consumer,selection([path])[0],path)
        self.assertEqual(selection(["tests/fixtures/plugin-tracks/v1-expected.json"])[0],[R,"planner"])
        self.assertEqual(selection(["tests/system/soft_runtime_acceptance.py"])[0],[R,"plugin-isolation"])

    def test_optional_recorder_and_campus_consumers(self):
        for path in ("task_recorder/ros_source.py","task_recorder/collect.py","compose/task-recorder.yaml",
                     "scripts/record-task.sh","scripts/record-task.ps1","tests/test_task_recording_source.py"):
            self.assertEqual(selection([path])[0], [R,"board","campus-world"], path)
        for path in ("scripts/package_robot.py","tests/system/recording_board_smoke.py"):
            self.assertEqual(selection([path])[0], [R,"board"], path)
        for path in ("task_recorder/service.py","task_recorder/live_map.html","task_recorder/live_map.py",
                     "task_recorder/global_map.py","tests/test_live_exploration_map.py","tests/test_recording_global_map.py"):
            self.assertEqual(selection([path])[0], [R,"board","campus-world"], path)
        for path in ("task_recorder/promo_studio.py","task_recorder/promo_director.cjs",
                     "compose/task-recorder-promo.yaml"):
            self.assertTrue({R,"planner","board","ui","campus-world"} <= set(selection([path])[0]), path)
        for path in ("tests/system/recording_map_acceptance.py","tests/system/recording_camera_fixture.py",
                     "tests/system/recorder_campus_binding.py","tests/system/recording_map_browser.py",
                     "task_recorder/map_view.py","task_recorder/map-view.html","tests/test_recording_map_view.py",
                     "task_recorder/render.py","task_recorder/showcase.py",
                     "tests/test_recording_trace_view.py","tests/system/record_unknown_campus.py"):
            self.assertEqual(selection([path])[0], [R,"campus-world"], path)

    def test_recording_fixtures_stay_off_board(self):
        for name in ("commission_recording", "long_mission_world", "record_long_mission", "render_rover_video", "mission_watch_page"):
            self.assertEqual(selection([f"tests/system/{name}.py"])[0], [R], name)
        self.assertEqual(selection(["tests/test_mission_recording.py"])[0], [R,"rover-commissioning"])
        self.assertEqual(selection(["tests/system/record_long_mission.py","exploration/frontier.py"])[0],
                         [R,"planner","board","campus-world","rover-commissioning"])

    def test_rover_commissioning_consumers(self):
        self.assertEqual(selection(["deploy/robot/README.md"])[0], [R])
        for name in ("scripts/release_robot.py", "tests/test_robot_release.py", "docker/Dockerfile.orin-runtime",
                     "scripts/orin_oci_release.py", "scripts/orin_site_deploy.sh"):
            self.assertEqual(selection([name])[0], [R,"board"], name)
        for name in ("scripts/robot.sh", "calibration/targets.py", "calibration/ros_capture.py",
                     "calibration/station/bindings.example.json", "tests/test_factory_targets.py",
                     "tests/system/factory_ros_capture.py"):
            self.assertEqual(selection([name])[0], [R,"board"], name)
        for name in ("calibration/checks.py", "calibration/factory.py", "tests/test_factory_calibration.py"):
            self.assertEqual(selection([name])[0], [R,"board","rover-commissioning"], name)
        self.assertEqual(selection(["exploration/map_artifact.py"])[0],[R,"board","campus-world","rover-commissioning"])
        self.assertEqual(selection(["exploration/frontier.py"])[0],[R,"planner","board","campus-world","rover-commissioning"])
        self.assertIn("planner",selection(["exploration/survey_strategy.py"])[0])
        for name in ("exploration/ros_sim.py",
                     "tests/test_exploration_frontier.py", "tests/system/commission_exploration.py"):
            self.assertEqual(selection([name])[0], [R,"rover-commissioning"], name)
        for name in ("perception/node.py", "agent/module_journal.py", "sim/bridge.yaml", "sim/world.sdf",
                     "src/edge_core/src/node.cpp", "src/edge_gateway/src/node.cpp", "client/mission.py"):
            self.assertIn("rover-commissioning", selection([name])[0], name)

    def test_bilingual_console_consumers(self):
        # SDD-098: the language runtime, dictionary shards and their coverage test reach every console page.
        for path in ("console/web/i18n.js", "console/web/i18n/en.js", "console/web/i18n/skip.json",
                     "console/web/i18n/shards/en-app.json", "scripts/i18n_scan.mjs", "scripts/i18n_build.mjs",
                     "tests/console_i18n.test.mjs"):
            self.assertTrue({"ui", "console-missions", "plugin-isolation"} <= set(selection([path])[0]), path)

    def test_map_and_model_plugin_consumers(self):
        for path in ("exploration/public_scope_ros.py","model_provider/indoor_vision.py","compose/lingao-survey-vision.yaml"):
            self.assertTrue({"planner","model","observations","plugin-isolation","rover-commissioning"} <= set(selection([path])[0]))
        self.assertEqual(selection(["perception/map3d/provider.py"])[0],
                         [R,"planner","observations","board","plugin-isolation","campus-world"])
        self.assertIn("campus-world", selection(["perception/map3d/web/mesh.js"])[0])
        self.assertEqual(selection(["model_provider/provider.py"])[0],[R,"planner","model","plugin-isolation"])
        self.assertEqual(selection(["tests/system/map_model_isolation.py"])[0],[R,"plugin-isolation"])
        self.assertEqual(selection(["tests/map_planar.test.mjs","tests/map_spatial.test.mjs"])[0],[R,"plugin-isolation"])
        for path in ("console/server/cockpit_streams.py", "console/server/cockpit_semantics.py",
                     "console/server/interaction_hub.py", "tests/test_cockpit_colored_cloud.py",
                     "tests/test_cockpit_semantics.py", "tests/test_human_interaction.py"):
            self.assertTrue({"observations", "board", "ui"} <= set(selection([path])[0]), path)
        for path in ("tests/cockpit_semantics.test.mjs", "tests/map_console_scan.test.mjs",
                     "tests/human_interaction.test.mjs"):
            self.assertTrue({"ui", "console-missions"} <= set(selection([path])[0]), path)
        for path in ("compose/desktop-monitor.yaml", "tests/system/lingao_lidar_color_scene.py",
                     "tests/system/lingao_lidar_color_acceptance.py"):
            self.assertTrue({"ui", "observations", "console-missions"} <= set(selection([path])[0]), path)
        for path in ("console/web/calibration-map.js", "tests/test_semantic_map_workbench.py",
                     "tests/map_semantic_workbench.test.mjs"):
            self.assertTrue({R, "planner", "ui", "campus-world", "rover-commissioning", "plugin-isolation"}
                            <= set(selection([path])[0]), path)
        for plugin in ("compose/rgbd-hardware.yaml","perception/rgbd/pairs.py","map-inputs/points.json","perception/camera/frames.py"):
            self.assertEqual(selection([plugin])[0],[R,"planner","observations","board","plugin-isolation"])

    def test_evolution_consumers(self):
        for name in ("client/plugin_design.py","client/plugin_design_watch.py","client/event_sink.py",
                     "contracts/design/ros-observation.json","client/design_contracts.py","client/bounded_http.py",
                     "client/software_author_watch.py"):
            self.assertEqual(selection([name])[0],[R,"planner","observations","agent-faults","board"])
        self.assertEqual(selection(["client/software_provider.py"])[0],[R,"planner","agent-faults"])
        self.assertEqual(selection(["client/watchdog.py"])[0],[R,"planner","observations","board"])
        self.assertEqual(selection(["tests/system/watchdog_mounts.py"])[0],[R,"observations","board"])
        self.assertEqual(selection(["tests/system/event_backlog_probe.py"])[0],[R,"observations"])
        chosen = selection(["agent/series_tools.py"])[0]
        for stage in ("planner","agent-contracts","agent-faults","observations","model","board"):
            self.assertIn(stage,chosen)

    def test_examples(self):
        self.assertEqual(selection(["client/hardware_preflight.py"])[0],[R,"board"])
        self.assertEqual(selection(["tests/system/campus_texture_browser.mjs"])[0],[R,"plugin-isolation","campus-world"])
        self.assertEqual(selection(["scene/campus_large/build.py","compose/campus.yaml"])[0],[R,"campus-world"])
        for name in ("campus_route_geometry","campus_station_probe","campus_forms","campus_round_trip",
                     "campus_trajectory_truth"):
            self.assertEqual(selection(["tests/system/"+name+".py"])[0],[R,"campus-world"])
        self.assertEqual(selection(["scripts/campus-navigation.ps1"])[0],
                         [R,"planner","motion-world","console-missions","places","ui","campus-world"])
        self.assertTrue({"planner","motion-world","ui","campus-world"}.issubset(
            selection(["navigation/grid_corridor.py"])[0]))
        for adapter_path in ("ros_adapter/contract.py", "ros_adapter/edge_adapter_wheeled/adapter.py",
                             "compose/lingao-survey-body.yaml", "tests/test_survey_native_guard.py", "tests/system/survey_native_guard.py",
                             "ros_adapter/slam_adapter.py", "ros_adapter/slam_manifests/fast_livo2.json",
                             "ros_adapter/graph_inspector.py", "compose/hardware-autonomy.yaml",
                             "capabilities/hardware-autonomy/site-default.json",
                             "compose/ros-adapter-wheeled.yaml", "tests/test_ros_control_adapter.py",
                             "tests/test_end_to_end_autonomy_loop.py", "tests/test_hardware_autonomy_readiness.py", "perception/manual_hd_map.py", "perception/las_field_importer.py", "scripts/embedded_control_plane.py", "compose/orin-nx-embedded.yaml", "tests/test_orin_nx_consolidation_and_las_field.py", "tests/system/real_field_las_orin_nx_sim.py", "tests/test_outdoor_gnss_relocalization.py", "tests/system/outdoor_reloc_end_to_end_sim.py", "agent/cloud_escalation.py", "ros_adapter/frontier_direct_control.py", "ros_adapter/bringup_selftest.py", "perception/sim_lingao_twin.py", "tests/test_bringup_selftest.py", "tests/test_cockpit_and_local_fusion.py", "frontier_harness/agent_loop.py", "frontier_harness/sandbox.py", "frontier_harness/mcp_server.py", "compose/frontier-brain.yaml", "capabilities/frontier-brain/frontier-policy.json", "tests/test_frontier_brain_and_direct_control.py"):
            self.assertIn("planner", selection([adapter_path])[0], adapter_path)
        self.assertEqual(selection(["docs/specs/example.md"])[0], [R])
        self.assertEqual(selection(["CHANGELOG.md", "compose/README.md", "scripts/publish_wiki.py",
                                    ".github/copilot-instructions.md"])[0], [R])
        self.assertEqual(selection(["agent/contracts.json"])[0], [R,"planner","agent-contracts","agent-faults","model"])
        for path in ("src/edge_interfaces/srv/GetMission.srv","unclassified/kernel.rs",
                     ".github/workflows/ci.yml","tests/system_suite.py","compose.yaml"):
            self.assertEqual(selection([path])[0],list(STAGES))
        self.assertEqual(selection(["tests/test_outdoor_resource_accounting.py"])[0],
                         selection(["tests/system/outdoor_reloc_end_to_end_sim.py"])[0])
        self.assertIn("motion-world", selection(["src/edge_gateway/src/node.cpp"])[0])
        self.assertIn("places", selection(["perception/node.py"])[0])
        self.assertIn("motion-world", selection(["scene/campus.json"])[0])
        self.assertIn("ui", selection(["agent/planning.py"])[0])
        for path in ("agent/planning.py", "agent/tracing.py"):
            self.assertIn("board", selection([path])[0])
        for path in ("contracts/planner-profile.json", "contracts/site.json", "plugins/new-tool.json",
                     "scene/plugins/preview-route.json"):
            self.assertIn("planner", selection([path])[0], path)
        self.assertEqual(selection(["src/new-prompt.md"])[0],list(STAGES))
        self.assertIn("scene-binding", selection(["agent/service.py","scene/provider.py"])[0])
        self.assertEqual(selection(["tests/system/lifecycle_acceptance.py"])[0], [R,"agent-faults"])
        self.assertEqual(selection(["examples/timestamp-audit/provider.py"])[0], [R,"planner","agent-faults"])
        self.assertEqual(selection(["examples/result-verifiers/verifier.py"])[0], [R,"planner","agent-contracts","agent-faults"])
        self.assertIn("board",selection(["plugins/runtime/image-check.json"])[0])
        self.assertEqual(selection(["agent/author_tool.py"])[0], [R,"planner","observations","agent-faults"])
        self.assertEqual(selection(["tests/system/module_bus_acceptance.py"])[0], [R,"observations"])
        for path in ("agent/service.py", "agent/module_journal.py","agent/runtime_plugins.py","client/plugin_author_watch.py"):
            self.assertIn("observations",selection([path])[0])
        for path in ("agent/plugin_manager.py","client/plugin_manager_watch.py","policies/plugin-recovery.json"):
            self.assertEqual(selection([path])[0], [R,"planner","observations","agent-faults","board"])
        self.assertIn("board",selection(["plugins/derived/derived.speed_kmh.json"])[0])
        for path in ("console/web/review.js","tests/system/review_browser.mjs"):
            self.assertEqual(selection([path])[0], [R,"console-missions","places","ui","plugin-isolation"])
        for path in ("console/web/sessions.js", "tests/system/session_browser.mjs"):
            self.assertEqual(selection([path])[0], [R,"console-missions","places","ui","plugin-isolation"])
        self.assertEqual(selection(["tests/system/session_evidence_acceptance.py"])[0],
                         [R,"console-missions","places","ui"])
        for path in ("evidence/provider.py", "evidence/public_source.py", "client/register_evidence.py"):
            selected = selection([path])[0]
            for consumer in ("planner", "observations", "console-missions", "places", "ui", "board"):
                self.assertIn(consumer, selected, path)
        for path in ("sessions_plugin/provider.py", "client/register_session.py"):
            for consumer in ("observations", "ui", "places", "board"):
                self.assertIn(consumer, selection([path])[0], path)
        self.assertTrue(
            {"planner", "board", "ui", "rover-commissioning"} <= set(selection(["tests/test_sdd090_offline_field_autonomy.py"])[0])
        )
        self.assertTrue(
            {"ui", "console-missions", "places"} <= set(selection(["tests/console_motion_and_atlas.test.mjs"])[0])
        )
        self.assertEqual(selection(["analysis/orin_benchmark_gate.py"])[0], [R])
        self.assertEqual(selection(["analysis/field_braking_witness.py"])[0], [R])
        self.assertTrue(
            {"planner", "board", "rover-commissioning"} <= set(selection(["scripts/orin_nx_board_benchmark.py"])[0])
        )
        self.assertTrue(
            {"planner", "board", "rover-commissioning"} <= set(selection(["tests/test_orin_prelaunch_rectification.py"])[0])
        )
        self.assertTrue(
            {"planner", "board", "rover-commissioning"} <= set(selection(["tests/test_sdd095_prelaunch_hardening.py"])[0])
        )
        self.assertTrue(
            {"ui", "console-missions", "places"} <= set(selection(["tests/console_staleness_and_concurrency.test.mjs"])[0])
        )
        self.assertEqual(selection([".github/CODEOWNERS", ".github/rulesets/branches-team-review.json"])[0], [R])
        for mod in ("exploration/survey_published_map.py", "exploration/survey_transport.py"):
            self.assertTrue({"planner", "ui", "rover-commissioning"} <= set(selection([mod])[0]), mod)
        self.assertEqual(selection(["edge_contracts/scan_fusion.py"])[0], list(STAGES))
        self.assertEqual(selection(["edge_contracts/collab_eval.py"])[0], list(STAGES))
        self.assertEqual(selection(["analysis/collab_eval.py"])[0], [R])
        for mod in ("collab_eval/store.py", "collab_eval/service.py", "console/web/collab-eval-workbench.js",
                    "tests/test_collab_eval_plugin.py", "tests/console_collab_eval_workbench.test.mjs"):
            self.assertTrue({"observations", "ui", "plugin-isolation"} <= set(selection([mod])[0]), mod)
        self.assertEqual(selection(["edge_contracts/nav2_planner.py"])[0], list(STAGES))
        for mod in ("navigation/ackermann_planner.py", "compose/nav2-planner-readonly.yaml",
                    "docker/Dockerfile.nav2-planner", "capabilities/nav2-planner/config/nav2_readonly_planner.yaml",
                    "tests/test_sdd097_nav2_roam_fusion.py", "tests/system/nav2_roam_paired_acceptance.py"):
            self.assertTrue({"planner", "board", "plugin-isolation", "rover-commissioning"} <= set(selection([mod])[0]), mod)
        for mod in ("ros_adapter/nav2_readonly_bridge.py", "ros_adapter/manifests/ackermann_ugv_wheeled.json"):
            self.assertTrue({"planner", "board", "rover-commissioning"} <= set(selection([mod])[0]), mod)
        for mod in ("skill_consolidator/consolidator.py", "skill_consolidator/microbench.py",
                    "tests/test_sdd100_skill_consolidation.py", "tests/test_sdd100_resume.py",
                    "tests/test_sdd100_publication.py"):
            self.assertTrue({"planner", "agent-contracts", "campus-world", "rover-commissioning"} <= set(selection([mod])[0]), mod)


if __name__=="__main__":
    unittest.main()
