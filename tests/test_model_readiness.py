"""Distinguish an Ollama cold start from deployment or model identity failures."""
import base64
import io
import json
from pathlib import Path
from subprocess import CompletedProcess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent / "system"))
import evidence_model_acceptance as evidence
import model_readiness
from plugin_manager_acceptance import stack_config


class ModelReadiness(unittest.TestCase):
    args = (Path("compose.json"), "test-project", {}, model_readiness.DEFAULT_MODEL)

    def test_author_and_cache_use_the_same_default_and_allow_an_explicit_legacy_tag(self):
        self.assertEqual(model_readiness.DEFAULT_MODEL, "qwen3.5:2b")
        for options, tag in (({}, "qwen3.5:2b"), ({"model":"qwen3:1.7b"}, "qwen3:1.7b"), ({"model":"qwen2.5:1.5b"}, "qwen2.5:1.5b")):
            with self.subTest(tag=tag), TemporaryDirectory() as temp:
                config = stack_config("test-image", Path(temp), "read-only-home", **options)
                command = config["services"]["author"]["command"]
                self.assertEqual(command[command.index("--model") + 1], tag)
                self.assertIn("model_seed:/cache:ro", config["services"]["seed"]["volumes"])

    def test_evidence_request_rejects_an_unexpected_model_before_running_generated_sql(self):
        for tag in ("qwen3.5:2b", "qwen3:1.7b", "qwen2.5:1.5b"):
            with self.subTest(tag=tag), patch.object(evidence, "build_opener") as http, \
                 patch.object(evidence.subprocess, "check_output") as send:
                http.return_value.open.side_effect = [
                    io.BytesIO(b'{"tasks":[{"id":"task","detail":"navigation.path_blocked"}]}'),
                    io.BytesIO(b'{"markdown":"fixture"}'), io.BytesIO(b'{}')]
                send.return_value = b'{"model":"other","message":{"content":"{}"}}'
                report = {"model":tag, "model_calls":[]}
                with self.assertRaisesRegex(ValueError, "different model"):
                    evidence.experiment("http://console", "http://evidence", "fixture", report, lambda: None)
                wire = send.call_args.kwargs["input"].split(b"b64decode('", 1)[1].split(b"'", 1)[0]
                body = json.loads(base64.b64decode(wire))
                self.assertEqual(body["model"], tag)
                self.assertIs(body.get("think"), False if tag in (model_readiness.DEFAULT_MODEL, "qwen3:1.7b") else None)
                self.assertEqual(http.return_value.open.call_count, 3)

    def test_refusal_then_matching_cache(self):
        refused = CompletedProcess([], 1, "", "Error: could not connect to ollama server")
        ready = CompletedProcess([], 0, "NAME ID\nqwen3.5:2b abcd", "")
        with patch.object(model_readiness.subprocess, "run", side_effect=[refused, ready]) as call, \
             patch.object(model_readiness.time, "sleep"):
            model_readiness.wait_for_cached_model(*self.args)
        self.assertEqual(call.call_count, 2)

    def test_unrelated_exec_failure_is_immediate(self):
        denied = CompletedProcess([], 126, "", "exec: permission denied")
        with patch.object(model_readiness.subprocess, "run", return_value=denied) as call:
            with self.assertRaisesRegex(RuntimeError, "126.*permission denied"):
                model_readiness.wait_for_cached_model(*self.args)
        self.assertEqual(call.call_count, 1)

    def test_prefix_does_not_substitute_for_exact_model(self):
        wrong = CompletedProcess([], 0, "NAME ID\nqwen3.5:2b-other abcd", "")
        with patch.object(model_readiness.subprocess, "run", return_value=wrong), \
             patch.object(model_readiness.time, "monotonic", side_effect=[10, 10, 11, 11]):
            with self.assertRaisesRegex(TimeoutError, "cached models.*2b-other"):
                model_readiness.wait_for_cached_model(*self.args, seconds=1)


if __name__ == "__main__":
    unittest.main()
