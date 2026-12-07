"""SDD-076: immutable method identity, passive computation and legacy route compatibility."""
import copy
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import Mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from calibration.board_provider import dispatch_compute
from calibration.method_provider import describe, dispatch
from calibration.methods import selected
from edge_contracts.calibration_method import description_digest, unpack_response, validate_description


class MethodProvider(unittest.TestCase):
    def setUp(self):
        self.profile = json.loads((ROOT / "calibration/station/gazebo-fixed-rover.json").read_text())
        self.directory = ROOT / "calibration/station/recognizers"
        self.method = selected(self.profile)

    def request(self, action, arguments=None):
        return dict(schema_version=1, action=action, method_sha256=self.method.sha256,
                    expected_description_sha256=description_digest(describe(self.method, self.profile)),
                    arguments=arguments or {})

    def test_describe_is_data_and_includes_actual_source_identities(self):
        response = dispatch_compute(self.profile, self.directory, "/method", self.request("describe"))
        description = validate_description(unpack_response(response, self.method.sha256))
        self.assertEqual(description["method_sha256"], self.method.sha256)
        self.assertNotIn("entrypoints", description["method"])
        self.assertNotIn("source_modules", description["method"])
        self.assertIn("calibration.circle_target", description["source_modules"])
        self.assertIn("calibration.board_provider", description["source_modules"])
        bad = copy.deepcopy(description)
        bad["method"]["entrypoints"] = {"fit": "arbitrary.module:execute"}
        with self.assertRaisesRegex(ValueError, "policy_invalid"):
            validate_description(bad)

    def test_wrong_digest_or_unknown_action_never_enters_compute(self):
        compute = Mock()
        for request in (dict(self.request("fit"), method_sha256="0" * 64),
                        self.request("arbitrary_exec"),
                        self.request("fit", {"method_sha256": "0" * 64}),
                        dict(self.request("fit"), endpoint="http://unregistered/")):
            with self.subTest(request=request), self.assertRaises(ValueError):
                dispatch(request, self.profile, self.directory, compute)
        compute.assert_not_called()

    def test_existing_route_preserves_context_and_identity(self):
        args = {"task_id": "original-task", "operation_id": "original-task/step/3",
                "trace_id": "original-trace", "observations": []}
        compute = Mock(return_value={"candidate": {"source": "read-only"}})
        response = dispatch(self.request("fit", args), self.profile, self.directory, compute)
        self.assertEqual(compute.call_args.args[2], "/fit")
        self.assertEqual(compute.call_args.args[3], dict(args, method_sha256=self.method.sha256))
        self.assertEqual(unpack_response(response, self.method.sha256), compute.return_value)
        with self.assertRaisesRegex(ValueError, "identity_invalid"):
            unpack_response(response, "0" * 64)

    def test_scoring_uses_original_geometry_without_an_actuation_entry(self):
        planes = [{"center_m": [0., 0., z], "normal": [0., 0., 1.], "offset_m": z}
                  for z in (1., 1.3, 1.7)]
        response = dispatch_compute(self.profile, self.directory, "/method",
                                    self.request("score_view_geometry", {"planes": planes}))
        result = unpack_response(response, self.method.sha256)
        self.assertEqual(result, self.method.call("score_view_geometry", planes))
        with self.assertRaisesRegex(ValueError, "action_unavailable"):
            dispatch_compute(self.profile, self.directory, "/method", self.request("move_to_pose"))

    def test_auxiliary_source_identity_change_is_rejected_before_compute(self):
        request = self.request("fit")
        request["expected_description_sha256"] = "0" * 64
        compute = Mock()
        with self.assertRaisesRegex(ValueError, "release_identity_changed"):
            dispatch(request, self.profile, self.directory, compute)
        compute.assert_not_called()

    def test_only_known_geometry_rejections_allow_new_pose_recovery(self):
        compute = Mock(side_effect=ValueError("independent hole center residual exceeds 25 mm"))
        with self.assertRaisesRegex(ValueError, "^geometry_rejected:"):
            dispatch(self.request("verify"), self.profile, self.directory, compute)
        compute.side_effect = ValueError("calibration_provider_source_changed_restart_required")
        with self.assertRaisesRegex(ValueError, "^calibration_provider_source_changed"):
            dispatch(self.request("verify"), self.profile, self.directory, compute)


if __name__ == "__main__":
    unittest.main()
