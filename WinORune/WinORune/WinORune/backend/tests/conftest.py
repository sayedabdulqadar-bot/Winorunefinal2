"""Shared pytest fixtures/configuration for the WinORune backend tests."""

import pathlib
import sys

# Ensure the backend directory is importable so `src.oncall_agent...` resolves.
_BACKEND_DIR = pathlib.Path(__file__).resolve().parents[1]
if str(_BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(_BACKEND_DIR))
