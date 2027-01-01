"""Tests of the Home Assistant shell against a real Home Assistant and a fake bus gateway on 127.0.0.1.

    python -m pytest tests/ha        from the root of the repository, with homeassistant and
                                     pytest-homeassistant-custom-component installed

Without Home Assistant the whole package is skipped, so `python3 -m unittest discover` stays green.
"""
import importlib.util
import unittest

if importlib.util.find_spec("homeassistant") is None:
    raise unittest.SkipTest("Home Assistant is not installed")
