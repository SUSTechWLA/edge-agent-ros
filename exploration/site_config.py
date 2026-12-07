"""Compile the configured site extension and optional verified calibration provenance."""
import json
import os
from pathlib import Path
import re


CALIBRATION_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,239}")


def _resolve_calibration_override(config: dict) -> None:
    receipt_path = (os.environ.get("EDGE_SURVEY_CALIBRATION_RECEIPT") or "").strip()
    explicit_id = (os.environ.get("EDGE_SURVEY_CALIBRATION_ID") or "").strip()
    if receipt_path:
        payload = json.loads(Path(receipt_path).read_bytes())
        if not isinstance(payload, dict) or payload.get("verified") is not True:
            raise ValueError("unverified_calibration_receipt")
        cal_id = (
            payload.get("calibration_id")
            or payload.get("calibration_revision")
            or payload.get("revision")
            or payload.get("digest")
        )
        if not isinstance(cal_id, str) or not CALIBRATION_ID_RE.fullmatch(cal_id):
            raise ValueError("invalid_calibration_receipt_id")
        config["calibration_id"] = cal_id
        config["calibration_provenance"] = {
            "source": "verified_calibration_receipt",
            "calibration_id": cal_id,
            "task_id": payload.get("task_id"),
        }
        return
    if explicit_id:
        if not CALIBRATION_ID_RE.fullmatch(explicit_id):
            raise ValueError("invalid_calibration_id_override")
        config["calibration_id"] = explicit_id
        config["calibration_provenance"] = {
            "source": "env_calibration_id",
            "calibration_id": explicit_id,
        }


def site_config(base):
    config = json.loads(Path(base).read_bytes())
    extension = os.environ.get("EDGE_CAMPUS_SITE_EXTENSION")
    if extension:
        site = json.loads(Path(extension).read_bytes())
        config.update(navigation_map_id=site["navigation_map_id"], area=site["area"], site=site,
                      observed_prefix=True)
        for optional_key in (
            "leg_timeout_s",
            "timeout_s",
            "max_goals",
            "floor_survey",
            "scan_source",
            "survey_execution",
            "locomotion_profile",
            "allow_live_window",
            "allow_mapless_navigation",
            "enu_origin",
            "max_gnss_snap_m",
            "require_global_alignment",
            "auto_relocalize_on_boot",
            "reloc_bootstrap_dist_m",
            "cloud_escalation",
        ):
            if optional_key in site:
                config[optional_key] = site[optional_key]
    if os.environ.get("EDGE_AUTO_RELOCALIZE") == "0":
        config["auto_relocalize_on_boot"] = False
    elif os.environ.get("EDGE_AUTO_RELOCALIZE") == "1":
        config["auto_relocalize_on_boot"] = True
    if os.environ.get("EDGE_SURVEY_AUTONOMOUS_SKIP") == "1":
        config["autonomous_skip_unreachable"] = True
    if os.environ.get("EDGE_CLOUD_ESCALATION_ENABLED") == "1":
        esc = dict(config.get("cloud_escalation") or {})
        esc["enabled"] = True
        if os.environ.get("EDGE_CLOUD_ESCALATION_URL"):
            esc["url"] = os.environ["EDGE_CLOUD_ESCALATION_URL"]
        if os.environ.get("EDGE_CLOUD_ESCALATION_MODEL"):
            esc["model"] = os.environ["EDGE_CLOUD_ESCALATION_MODEL"]
        config["cloud_escalation"] = esc
    _resolve_calibration_override(config)
    return config
