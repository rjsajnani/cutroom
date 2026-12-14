"""Cutroom's minimal local configuration shim; no cloud API configuration."""
import os

LOCAL_OUTPUT_DIR = os.path.abspath(os.getenv("LOCAL_OUTPUT_DIR", "data/media"))
