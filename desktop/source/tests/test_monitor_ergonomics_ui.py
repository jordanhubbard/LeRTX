"""Offscreen operator-ergonomics checks for the accuracy monitor and joint-limit discovery dialogs."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
import tempfile
import threading
import types
import unittest
from pathlib import Path

from lertx.limit_discovery import ARM_PHRASE, ProbeSettings


def discovery(tmp_path, delay=0):
    from lertx.limit_discovery_ui import SimulatedSession, build_discovery_dialog
    return build_discovery_dialog(tmp_path / "config.json", lambda r: SimulatedSession(r, delay=delay), None, "follower", interval_ms=10**6)


class MonitorErgonomicsUiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from lertx.ui import build_application
        cls.app = build_application([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_path = Path(tmp.name)

    def test_idle_limits_match_real_probe_settings(self):
        d = discovery(self.tmp_path)
        try:
            s = ProbeSettings()
            assert f"{s.speed:.0f} ticks/s" in d.limits_label.text() and f"{s.torque_limit}/1000" in d.limits_label.text()
        finally:
            d.close()

    def test_accessible_names_and_arm_guards(self):
        d = discovery(self.tmp_path)
        try:
            for w in (d.arm_text, d.stop_button, d.progress, d.message, *d.joint_checks.values()):
                assert w.accessibleName()
            d.arm_text.setText("nope"); d.arm()
            assert not d.start_button.isEnabled() and "#c62828" in d.message.styleSheet()
            for b in d.joint_checks.values():
                b.setChecked(False)
            d.arm_text.setText(ARM_PHRASE); d.arm()
            assert "at least one joint" in d.message.text() and not d.start_button.isEnabled()
        finally:
            d.close()

    def test_controls_locked_while_running_and_phrase_cleared(self):
        d = discovery(self.tmp_path, delay=.01)
        try:
            d.arm_text.setText(ARM_PHRASE); d.arm()
            assert d.arm_text.text() == "" and d.start_button.isEnabled() and d.message.styleSheet() == ""
            d.start()
            assert not d.arm_button.isEnabled() and not d.arm_text.isEnabled()
            assert not any(b.isEnabled() for b in d.joint_checks.values())
            assert d.stop_button.isEnabled()
            threading.Event().wait(.1)
            d.emergency_stop(); d.thread.join(20); d.refresh()
            assert "ABORTED" in d.state_label.text()
            assert d.arm_button.isEnabled() and d.arm_text.isEnabled() and not d.start_button.isEnabled()
        finally:
            d.close()

    def test_live_session_failure_is_readable(self):
        from lertx.limit_discovery_ui import build_discovery_dialog

        def boom(role):
            raise ValueError("No follower arm is assigned and attached (missing). Assign it in Devices first.")
        d = build_discovery_dialog(self.tmp_path / "config.json", boom, None, "follower", interval_ms=10**6)
        try:
            d.arm_text.setText(ARM_PHRASE); d.arm()
            assert "Assign it in Devices" in d.message.text() and not d.start_button.isEnabled()
        finally:
            d.close()

    def test_accuracy_labels_and_contrast(self):
        from lertx.accuracy_ui import MockFeed, STATUS_STYLE, build_accuracy_dialog
        d = build_accuracy_dialog(MockFeed(seed=1), None, interval_ms=10**6)
        try:
            for w in (d.indicator, d.summary, d.camera_label, d.latency_label, d.alert_list, d.hint):
                assert w.accessibleName()
            assert "never sends motor commands" in d.findChild(type(d.indicator)).text()
            assert STATUS_STYLE["degraded"][0] != "#f9a825"
            assert not d.hint.isVisible()
        finally:
            d.close()

    def test_live_no_data_shows_actionable_hint(self):
        from lertx.accuracy_ui import LiveFeed, build_accuracy_dialog
        owner = types.SimpleNamespace()
        d = build_accuracy_dialog(LiveFeed(owner), None, interval_ms=10**6)
        try:
            d.show()
            assert d.state["status"] == "no-data" and "NO DATA" in d.indicator.text()
            assert "read-only" in d.hint.text() and d.hint.isVisible()
            assert "SIMULATED" not in d.windowTitle()
        finally:
            d.close()
