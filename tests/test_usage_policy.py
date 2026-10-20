"""Run admission only: no subscriptions, network requests or model launches."""
import pytest

from metricer_relay.usage_policy import allowance_problem, has_run_cap, validate_usage


def usage(version=2, **changes):
    return {'version': version, 'expires_at': None, 'max_runs_total': None,
            'max_runs_per_day': None, **changes}


def test_continuous_policy_has_no_artificial_count_or_expiry_gate():
    p = usage()
    validate_usage(p, legacy_ceiling=30, now=10**12)
    assert not has_run_cap(p)
    assert allowance_problem(p, total=10**9, today=10**9) is None


@pytest.mark.parametrize('changes', [
    {'version': 1}, {'version': True}, {'version': 3},
    {'expires_at': float('nan')}, {'expires_at': float('inf')},
    {'expires_at': False}, {'expires_at': -1},
    {'max_runs_total': 0}, {'max_runs_total': True},
    {'max_runs_per_day': -1}, {'max_runs_per_day': 1.5},
    {'max_runs_per_day': 'none'},
    {'max_runs_total': 2, 'max_runs_per_day': 3},
])
def test_unbounded_is_explicit_not_a_malformed_policy(changes):
    with pytest.raises(ValueError):
        validate_usage(usage(**changes), legacy_ceiling=30)


def test_legacy_caps_expiry_and_existing_errors_are_preserved():
    p = usage(version=1, expires_at=100, max_runs_total=3, max_runs_per_day=2)
    validate_usage(p, legacy_ceiling=30, now=99)
    assert 'daily' in allowance_problem(p, total=2, today=2)
    assert '3 of 3' in allowance_problem(p, total=3, today=0)
    with pytest.raises(ValueError, match='expired'):
        validate_usage(p, legacy_ceiling=30, now=100)
    validate_usage(p, legacy_ceiling=30, now=100, allow_expired=True)
    with pytest.raises(ValueError, match='version 1'):
        validate_usage({**p, 'max_runs_total': 31}, legacy_ceiling=30, now=99)


def test_optional_production_bounds_still_enforce_whichever_is_set():
    for p, total, today in ((usage(max_runs_per_day=100), 200, 100),
                            (usage(max_runs_total=100), 100, 0)):
        validate_usage(p, legacy_ceiling=30)
        assert has_run_cap(p) and allowance_problem(p, total, today)
    p = usage(expires_at=10)
    with pytest.raises(ValueError, match='expired'):
        validate_usage(p, legacy_ceiling=30, now=10)
