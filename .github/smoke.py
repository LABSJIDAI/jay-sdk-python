"""The built wheel installed alone: it imports, tracks on a fake Jay and, with `cli`, has `jay`."""

import subprocess
import sys
from importlib.metadata import version

import jay_sdk
from jay_sdk.testing import FakeJay

assert jay_sdk.__version__ == version("jay-sdk")
assert "site-packages" in jay_sdk.__file__, jay_sdk.__file__

jay = FakeJay()
with jay.track("smoke__check"):
    pass
assert [run.outcome for run in jay.runs] == ["succeeded"]

if "cli" in sys.argv:
    import cryptography  # noqa: F401

    subprocess.run(["jay", "--help"], check=True, stdout=subprocess.DEVNULL)
