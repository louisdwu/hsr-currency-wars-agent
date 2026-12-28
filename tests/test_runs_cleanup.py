import datetime as dt
from pathlib import Path

from cwagent.orchestrator import cleanup


def _mk_run(root: Path, name: str, *, with_text: bool = True) -> Path:
    d = root / name
    d.mkdir(parents=True)
    for sub in ("shots", "vision", "debug", "requests"):
        s = d / sub
        s.mkdir()
        (s / "a.bin").write_bytes(b"x" * 1024)
    if with_text:
        (d / "report.md").write_text("ok", encoding="utf-8")
        (d / "meta.json").write_text("{}", encoding="utf-8")
    return d


def test_cleanup_removes_only_old_heavy_subdirs(tmp_path: Path):
    now = dt.datetime(2026, 12, 29, 8, 0, 0)
    old_run = _mk_run(tmp_path, "20261226-120000_test")
    recent_run = _mk_run(tmp_path, "20261228-120000_test")
    active_old = _mk_run(tmp_path, "20261225-120000_active")

    removed, freed = cleanup.cleanup_old_run_assets(
        tmp_path, keep_days=2, exclude=active_old, now=now,
    )
    assert removed == 4
    assert freed == 4096
    for sub in cleanup.HEAVY_SUBDIRS:
        assert not (old_run / sub).exists()
        assert (recent_run / sub).exists()
        assert (active_old / sub).exists()
    assert (old_run / "report.md").exists()
    assert (old_run / "meta.json").exists()


def test_cleanup_disabled_when_keep_days_zero(tmp_path: Path):
    now = dt.datetime(2026, 12, 29, 8, 0, 0)
    old_run = _mk_run(tmp_path, "20261220-120000_test")
    removed, freed = cleanup.cleanup_old_run_assets(tmp_path, keep_days=0, now=now)
    assert (removed, freed) == (0, 0)
    assert (old_run / "shots").exists()


def test_maybe_cleanup_daily_runs_once_per_day(tmp_path: Path):
    cleanup._last_cleanup_day = ""
    day1 = dt.datetime(2026, 12, 29, 8, 0, 0)
    _mk_run(tmp_path, "20261226-080000_a")
    first = cleanup.maybe_cleanup_daily(tmp_path, keep_days=2, now=day1)
    assert first == (4, 4096)
    _mk_run(tmp_path, "20261226-090000_b")
    assert cleanup.maybe_cleanup_daily(tmp_path, keep_days=2, now=day1) is None
    day2 = dt.datetime(2026, 12, 30, 8, 0, 0)
    assert cleanup.maybe_cleanup_daily(tmp_path, keep_days=2, now=day2) == (4, 4096)
