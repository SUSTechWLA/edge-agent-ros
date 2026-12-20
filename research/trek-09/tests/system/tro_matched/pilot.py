"""Nine diagnostic runs, excluded from the formal matrix."""
from pathlib import Path
import tempfile
from uuid import uuid4

from tests.system.tro_rua.__main__ import ROOT, verify_upstream
from tests.system.tro_rua.component import dump
from .station import design, trial


if __name__ == "__main__":
    src = ROOT/".ci-results/tro-rua"
    verify_upstream(src)
    out = ROOT/"artifacts/verification/tro-matched"/("pilot-" + uuid4().hex)
    out.mkdir(parents=True)
    print(out)
    with tempfile.TemporaryDirectory() as tmp:
        for item in design(True):
            result = trial(item, src, Path(tmp))
            dump(out/(item["trial_id"]+"-"+item["method"]+".json"), result)
            print(item["method"], item["case"], result["audit"], result["native"], flush=True)
