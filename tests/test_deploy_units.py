"""Static checks on the systemd units in deploy/.

The renderer runs on a board with no RTC, so a run right after boot can see
the last shutdown time (#301). It waits for NTP inside the service, bounded,
rather than through ``time-sync.target``: with ``systemd-time-wait-sync``
enabled that target waits forever offline, and ``OnCalendar=`` timers order
themselves after it implicitly — so an offline Pi would never render at all,
where it used to keep showing cached data.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICE = (ROOT / "deploy" / "dashboard.service").read_text()


def _values(key: str) -> list[str]:
    return re.findall(rf"^{key}=(.*)$", SERVICE, re.M)


def test_renderer_waits_for_time_sync_with_a_bound():
    waits = [v for v in _values("ExecStartPre") if "systemd-time-wait-sync" in v]
    assert len(waits) == 1
    assert waits[0].startswith("-"), "a timeout or missing helper must not fail the run"
    assert re.search(r"\btimeout \d+\b", waits[0]), "the wait must be bounded"


def test_renderer_is_not_gated_on_time_sync_target():
    ordering = " ".join(_values("After") + _values("Wants") + _values("Requires"))
    assert "time-sync.target" not in ordering


def test_pi_enable_does_not_enable_the_unbounded_wait():
    makefile = (ROOT / "Makefile").read_text()
    recipe = re.search(r"^pi-enable:.*?(?=^\S)", makefile, re.M | re.S)
    assert recipe and "systemd-time-wait-sync" not in recipe.group(0)


def test_renderer_has_a_bounded_lifetime():
    # Type=oneshot has no start timeout by default. The deadline must outlast
    # the 45 s clock-sync wait plus the 120 s fetch bound, and a run killed
    # only after the stop grace must still be gone before the next tick: a
    # unit still active when the timer elapses swallows that tick.
    (start,) = _values("TimeoutStartSec")
    (stop,) = _values("TimeoutStopSec")
    assert 45 + 120 < int(start)
    assert int(stop) > 0
    assert int(start) + int(stop) + _timer_accuracy() < _timer_interval()


def _timer_accuracy() -> int:
    timer = (ROOT / "deploy" / "dashboard.timer").read_text()
    (accuracy,) = re.findall(r"^AccuracySec=(\d+)s$", timer, re.M)
    return int(accuracy)


def _timer_interval() -> int:
    timer = (ROOT / "deploy" / "dashboard.timer").read_text()
    minutes = sorted(int(m) for m in re.findall(r"^OnCalendar=\*-\*-\* \*:(\d\d):00$", timer, re.M))
    gaps = {(b - a) % 60 for a, b in zip(minutes, minutes[1:] + minutes[:1])}
    (gap,) = gaps
    return gap * 60


def test_web_enable_advertises_the_dashboard_over_bonjour():
    avahi = (ROOT / "deploy" / "dashboard-web.avahi.service").read_text()
    assert "<type>_homedash._tcp</type>" in avahi
    assert "<port>__PORT__</port>" in avahi
    makefile = (ROOT / "Makefile").read_text()
    recipe = re.search(r"^web-enable:.*?(?=^\S)", makefile, re.M | re.S)
    assert recipe and "deploy/dashboard-web.avahi.service" in recipe.group(0)


def test_logrotate_names_a_user_for_the_group_writable_output_dir():
    """Without ``su``, logrotate skips both logs ("parent directory has insecure
    permissions") and exits 1. The logs are root-owned (systemd opens the
    ``append:`` targets as root), so only root can copytruncate them."""
    conf = (ROOT / "deploy" / "dashboard.logrotate").read_text()
    stanza = re.search(r"\{(.*?)\}", conf, re.S)
    assert stanza
    directives = [line.split() for line in stanza.group(1).splitlines() if line.strip()]
    assert ["su", "root", "root"] in directives
    logs = {v.removeprefix("append:") for v in _values("StandardOutput")}
    assert logs and all(log in conf for log in logs), "every append: log has a stanza"
