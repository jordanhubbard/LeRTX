"""Regression tests for the VTEAM-001 security / hardware-safety audit (docs/roadmap/security-review-vteam-001.md)."""
import re
import sys
import threading
import unittest
from pathlib import Path

from lertx.limit_discovery import LimitProbe, ProbeAborted, ProbeSettings, SimArm, SimServo
from lertx.usb_bus import FeetechBus
sys.path.insert(0, str(Path(__file__).parent))
from test_hardware import SerialRobot  # noqa: E402

ROOT = Path(__file__).resolve().parents[3]


class SecurityHardeningTests(unittest.TestCase):
    def test_emergency_ceilings_cannot_be_relaxed_or_disabled(self):
        for kw in [
        dict(abort_load=10**6), dict(abort_current=10**6), dict(abort_temperature=500), dict(abort_temperature=0),
        dict(max_lead=10**5), dict(max_lead=0), dict(contact_load=0), dict(contact_current=0),
        dict(sweep_timeout_margin=10**4), dict(settle_timeout=10**4), dict(settle_timeout=0)]:
            with self.subTest(kw=kw):
                with self.assertRaises(ValueError):
                    ProbeSettings(**kw)

    def test_defaults_and_tightened_ceilings_remain_valid(self):
        ProbeSettings()
        ProbeSettings(abort_load=200, contact_load=100, abort_temperature=45)

    def test_joint_that_cannot_back_off_aborts_instead_of_continuing(self):
        class Stuck(SimServo):
            """Binds against its hard stop: after contact it ignores every goal change."""
            def advance(self, dt):
                self.seen = getattr(self, 'seen', False) or bool(self.blocked)
                if self.seen:
                    self.velocity, self.load = 0., 40
                    return
                super().advance(dt)
        arm = SimArm({'elbow_flex': (800, 3200)})
        servo = Stuck(800, 3200, 2000, clock=arm.clock)
        arm.servos['elbow_flex'] = servo
        probe = LimitProbe('elbow_flex', servo, ProbeSettings(settle_timeout=1.), clock=arm.clock, sleep=arm.sleep)
        with self.assertRaises(ProbeAborted) as exc:
            probe.run()
        assert exc.exception.code == 'backoff-incomplete'
        assert not servo.torque and servo.writes[-1] == ('release',)

    def test_bus_serialises_emergency_release_with_in_flight_transaction(self):
        """An emergency write from another thread must wait for the current frame, never interleave with it."""
        serial = SerialRobot()
        bus = FeetechBus('test', serial_factory=lambda **kw: serial)
        bus.open()
        try:
            inside, release_first, order = threading.Event(), threading.Event(), []
            original = bus.packet.readTxRx

            def slow_read(*args):
                order.append('read-start')
                inside.set()
                release_first.wait(2)
                result = original(*args)
                order.append('read-end')
                return result
            bus.packet.readTxRx = slow_read
            reader = threading.Thread(target=lambda: bus.read(1, 40, 1))
            reader.start()
            assert inside.wait(2)
            writer = threading.Thread(target=lambda: (bus.write(1, 40, 0), order.append('write-done')))
            writer.start()
            writer.join(.2)
            assert writer.is_alive()          # blocked behind the in-flight read
            bus.packet.readTxRx = original
            release_first.set()
            reader.join(2)
            writer.join(2)
            assert order.index('read-end') < order.index('write-done')
        finally:
            bus.close()

    def test_windows_bootstrap_verifies_pinned_installer_hash_before_running_it(self):
        text = (ROOT / 'desktop/packaging/windows/bootstrap.ps1').read_text(encoding='utf-8')
        assert re.search(r"\$expectedSha256 = '[0-9a-f]{64}'", text)
        assert text.index('Get-FileHash') < text.index('Start-Process -FilePath $installer')
        assert 'throw "Python installer SHA-256 mismatch' in text
