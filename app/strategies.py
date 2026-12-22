"""Supported request strategies; the default remains multi."""

from typing import Literal

Strategy = Literal["single", "self_check", "multi", "adaptive"]
STRATEGIES = ("single", "self_check", "multi", "adaptive")


def call_limit(settings, strategy):
    return settings.max_calls if strategy == "single" else settings.team_max_calls
