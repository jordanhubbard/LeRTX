"""Accuracy monitor feeds (mock + live) and the desktop panel. Strictly read-only."""
import math
import time

import numpy as np

from .accuracy import (AccuracyMonitor, CameraFrame, JOINTS, ManualClock, MockCameraStream, MockMotorStream,
                       MotorReading, SimPose, Thresholds, demo_truth, frame_to_mask)

STATUS_STYLE = {
    "ok": ("#2e7d32", "ACCURATE"), "degraded": ("#8a6d00", "ONE SENSOR"),
    "warning": ("#b85400", "DRIFT WARNING"), "critical": ("#c62828", "OUT OF SYNC"),
    "no-data": ("#757575", "NO DATA"),
}

NO_DATA_HINT = ("No data yet. Connect the follower read-only in Hardware (with a saved calibration and joint binding), "
                "load the twin, and enable the camera. Either sensor alone gives a reduced-confidence reading.")


def indicator_text(snapshot):
    color, label = STATUS_STYLE[snapshot.status]
    score = "—" if snapshot.score is None else f"{snapshot.score * 100:.0f}%"
    return color, f"Twin accuracy {score} · {label}"


class MockFeed:
    """Deterministic simulated sensors; the simulated pose is the twin's pose, sensors add error."""
    simulated = True

    def __init__(self, seed=0, clock=None, thresholds=None, **motor_kwargs):
        self.clock = clock or ManualClock()
        self.monitor = AccuracyMonitor(thresholds, self.clock)
        self.motor = MockMotorStream(demo_truth, self.clock, seed=seed, **motor_kwargs)
        self.camera = MockCameraStream(demo_truth, self.clock, seed=seed + 1)
        self.step_s = 1 / 30

    def poll(self):
        self.clock.advance(self.step_s)
        now = self.clock()
        sim = SimPose(demo_truth(now), now)
        return self.monitor.update(self.motor.read(), sim, self.camera.read())


class LiveFeed:
    """Adapts the app's physical-preview telemetry, camera service and twin commands."""
    simulated = False

    def __init__(self, owner, role="follower", thresholds=None):
        self.owner, self.role = owner, role
        self.monitor = AccuracyMonitor(thresholds)
        self.sim = None
        self.pending = False
        self.last_sequence = -1

    def _request_sim(self):
        owner = self.owner
        if self.pending or not getattr(owner, "worker", None) or not getattr(owner, "_ready", False):
            return
        self.pending = True

        def done(result):
            self.pending = False
            if result:
                self.sim = SimPose({n: math.degrees(v) for n, v in result["pose"].items()}, result["at"])
        try:
            owner._command(lambda: owner.worker.expected_pose(self.role), done, rendering=True)
        except Exception:
            self.pending = False

    def _motor(self):
        item = getattr(self.owner, "physical_preview", None)
        item = item.roles.get(self.role) if item else None
        if not item:
            return None
        access = item["access"]
        snap = access.snapshot()
        sample, controller = snap.get("sample"), access.controller
        if snap["state"] not in ("read-only", "armed") or not sample or not controller.calibration or not controller.binding:
            return None
        values = sample.get("preview_observations") or sample["observations"]
        try:
            mapped, _ = controller.binding.map_preview(
                {n + ".pos": v for n, v in values.items()}, device_id=access.device_id,
                calibration_id=controller.calibration.identity, captured_at=sample["timestamp"],
                now=time.monotonic(), normalize_gripper=controller.binding_kind == "wizard", max_age=1e9)
        except Exception:
            return None
        return MotorReading({p.rsplit("/", 1)[-1]: math.degrees(v) for p, v in mapped.items()},
                            sample["timestamp"], sample["sequence"])

    def _camera(self):
        service = getattr(self.owner, "camera_service", None)
        image = getattr(service, "image", None)
        if image is None or service.frame_at is None:
            return None
        from PySide6.QtGui import QImage
        gray = image.convertToFormat(QImage.Format.Format_Grayscale8)
        w, h = gray.width(), gray.height()
        data = np.frombuffer(gray.constBits(), np.uint8, gray.bytesPerLine() * h).reshape(h, gray.bytesPerLine())[:, :w]
        step = max(1, w // 160)
        mask = frame_to_mask(data[::step, ::step], 128)
        return CameraFrame(mask, service.frame_at, int(service.frame_at * 1000))

    def poll(self):
        self._request_sim()
        return self.monitor.update(self._motor(), self.sim, self._camera())


def build_accuracy_dialog(feed, parent=None, on_status=None, interval_ms=250):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import (QCheckBox, QDialog, QGridLayout, QLabel, QListWidget, QVBoxLayout)

    class AccuracyDialog(QDialog):
        def __init__(self):
            super().__init__(parent)
            self.feed, self.state, self.snapshot = feed, {}, None
            self.setWindowTitle(("SIMULATED — " if feed.simulated else "") + "Physical vs simulation accuracy")
            self.resize(560, 520)
            layout = QVBoxLayout(self)
            note = QLabel("Read-only monitor: compares measured motor and camera feedback with the digital twin. "
                          "It never sends motor commands." + (" SIMULATED sensors — no hardware is used." if feed.simulated else ""))
            note.setWordWrap(True); layout.addWidget(note)
            self.indicator = QLabel(); self.indicator.setAccessibleName("Accuracy status"); layout.addWidget(self.indicator)
            self.hint = QLabel(); self.hint.setWordWrap(True); self.hint.setAccessibleName("Accuracy hint"); layout.addWidget(self.hint)
            self.summary = QLabel(); self.summary.setWordWrap(True); self.summary.setAccessibleName("Accuracy summary"); layout.addWidget(self.summary)
            grid = QGridLayout(); layout.addLayout(grid)
            for c, t in enumerate(("Joint", "Residual °", "Velocity res °/s")):
                grid.addWidget(QLabel(t), 0, c)
            self.joint_labels = {}
            for r, name in enumerate(JOINTS, 1):
                grid.addWidget(QLabel(name.replace("_", " ").title()), r, 0)
                for c in (1, 2):
                    label = QLabel("—"); grid.addWidget(label, r, c); self.joint_labels[name, c] = label
            self.camera_label = QLabel("Camera: —"); self.camera_label.setAccessibleName("Camera comparison"); layout.addWidget(self.camera_label)
            self.latency_label = QLabel("Latency: —"); self.latency_label.setAccessibleName("Sensor latency"); layout.addWidget(self.latency_label)
            self.alert_list = QListWidget(); self.alert_list.setAccessibleName("Drift alerts"); layout.addWidget(self.alert_list, 1)
            self.alert_list.setToolTip("Alerts clear automatically when the readings return within thresholds")
            self.freeze_motor = self.freeze_camera = None
            if feed.simulated:
                self.freeze_motor = QCheckBox("Freeze simulated motor feedback"); layout.addWidget(self.freeze_motor)
                self.freeze_camera = QCheckBox("Freeze simulated camera"); layout.addWidget(self.freeze_camera)
                self.freeze_motor.toggled.connect(lambda v: setattr(feed.motor, "frozen", v))
                self.freeze_camera.toggled.connect(lambda v: setattr(feed.camera, "frozen", v))
            self.timer = QTimer(self); self.timer.timeout.connect(self.poll); self.timer.start(interval_ms)
            self.finished.connect(lambda *_: self.timer.stop())
            self.poll()

        def poll(self):
            snap = self.snapshot = self.feed.poll()
            color, text = indicator_text(snap)
            self.indicator.setText(text)
            self.indicator.setStyleSheet(f"font-weight:bold;color:{color}")
            motor, camera = snap.motor, snap.camera
            self.summary.setText("Motor " + ("—" if motor is None else f"RMSE {motor['rmse']:.2f}° · max {motor['max_error']:.2f}° ({motor['worst_joint']})")
                                 + " · Fused weights " + (", ".join(f"{k} {v:.0%}" for k, v in snap.weights.items()) or "—"))
            for name in JOINTS:
                res = motor["residuals"].get(name) if motor else None
                vel = motor["velocity_residual_deg_s"].get(name) if motor else None
                self.joint_labels[name, 1].setText("—" if res is None else f"{res:+.2f}")
                self.joint_labels[name, 2].setText("—" if vel is None else f"{vel:+.1f}")
            sil = camera["silhouette"] if camera else None
            self.camera_label.setText("Camera: " + ("—" if not sil or sil["iou"] is None else
                                                    f"silhouette IoU {sil['iou']:.2f} · offset {sil['centroid_offset_px']:.1f}px"))
            lat = snap.latency
            fmt = lambda v: "—" if v is None else f"{v * 1000:.0f} ms"
            self.latency_label.setText(f"Latency: motor {fmt(lat['motor_age_s'])} · camera {fmt(lat['camera_age_s'])} · skew {fmt(lat['skew_s'])}")
            self.alert_list.clear()
            for a in snap.alerts:
                self.alert_list.addItem(f"[{a.severity.upper()}] {a.message}")
            self.hint.setText(NO_DATA_HINT if snap.status == "no-data" and not self.feed.simulated else "")
            self.hint.setVisible(bool(self.hint.text()))
            self.state = dict(status=snap.status, score=snap.score, alerts=[a.code for a in snap.alerts], indicator=text)
            if on_status:
                on_status(color, text, snap)
            return snap

    return AccuracyDialog()
