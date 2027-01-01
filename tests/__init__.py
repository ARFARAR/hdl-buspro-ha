"""Tests import the pure cores without importing the integration itself.

`hdl_bus` is registered here as an empty package that only knows where its
sub-packages live, so `hdl_bus.protocol` and `hdl_bus.bus` load with their
relative imports intact while `hdl_bus/__init__.py` (Home Assistant code) is
never executed. `protocol` stays available as a top-level alias of the same
module object.
"""
import importlib
import pathlib
import sys
import types

INTEGRATION_NAME = "hdl_bus"
INTEGRATION_DIR = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / INTEGRATION_NAME

if INTEGRATION_NAME not in sys.modules:
    package = types.ModuleType(INTEGRATION_NAME)
    package.__path__ = [str(INTEGRATION_DIR)]
    sys.modules[INTEGRATION_NAME] = package
    sys.modules["protocol"] = importlib.import_module(f"{INTEGRATION_NAME}.protocol")
