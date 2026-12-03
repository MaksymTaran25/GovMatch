"""Tests cover the pure parts of the backend: no MongoDB, no network, no model.

The two settings below are fixed before `app` is imported, so that a developer's own
backend/.env (which may hold an API key) cannot switch a test onto the Claude path
or make it load the local model.
"""
import os

os.environ["LLM_PROVIDER"] = "mock"
os.environ["LOCAL_LLM"] = "off"
