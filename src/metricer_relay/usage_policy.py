"""Explicit root-policy usage bounds; provider/subscription limits remain independent.

Version 1 retains acceptance-policy bounds. In version 2, JSON null disables
only the corresponding Relay run-count cap or policy expiry. It never disables
caller, source, asset, isolation, timeout, once-only or approval checks.
"""
from __future__ import annotations

import math
import time


def validate_usage(policy: dict, *, legacy_ceiling: int, allow_expired=False, now=None):
    version = policy.get('version')
    if type(version) is not int or version not in (1, 2):
        raise ValueError('usage policy version must be 1 or 2')
    for key in ('max_runs_total', 'max_runs_per_day'):
        value = policy[key]
        if version == 2 and value is None:
            continue
        if type(value) is not int or value < 1:
            raise ValueError(f'{key} must be a positive integer (or null in version 2)')
    total, daily = policy['max_runs_total'], policy['max_runs_per_day']
    if total is not None and daily is not None and daily > total:
        raise ValueError('daily run allowance must not exceed the total allowance')
    if version == 1 and total > legacy_ceiling:
        raise ValueError(f'version 1 run allowance must not exceed {legacy_ceiling}')
    expiry = policy['expires_at']
    if version == 2 and expiry is None:
        return
    if type(expiry) not in (int, float) or not math.isfinite(expiry) or expiry < 0:
        raise ValueError('expires_at must be a finite timestamp (or null in version 2)')
    if not allow_expired and (time.time() if now is None else now) >= expiry:
        raise ValueError('usage policy expired')


def has_run_cap(policy: dict) -> bool:
    return policy['max_runs_total'] is not None or policy['max_runs_per_day'] is not None


def allowance_problem(policy: dict, total: int, today: int) -> str | None:
    total_limit, daily_limit = policy['max_runs_total'], policy['max_runs_per_day']
    if total_limit is not None and total >= total_limit:
        return f'run allowance used ({total} of {total_limit})'
    if daily_limit is not None and today >= daily_limit:
        return f'daily run allowance used ({daily_limit} per UTC day)'
    return None
