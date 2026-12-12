import math
import unittest

import numpy as np

from lertx.accuracy import (AccuracyMonitor, CameraFrame, JOINTS, ManualClock, MockCameraStream, MockMotorStream,
                            MotorReading, SimPose, Thresholds, VelocityEstimator, demo_truth, fiducial_residual,
                            frame_to_mask, motor_metrics, render_planar_silhouette, silhouette_alignment)


def zero(_t):
    return {n: 0.0 for n in JOINTS}


def run(monitor, clock, motor, camera, steps, dt=1 / 30, truth=zero):
    snap = None
    for _ in range(steps):
        clock.advance(dt)
        snap = monitor.update(motor.read(), SimPose(truth(clock()), clock()), camera.read())
    return snap


class MotorMetricTests(unittest.TestCase):
    def test_residuals_rmse_max(self):
        sim = {n: 0.0 for n in JOINTS}
        meas = dict(sim, elbow_flex=3.0, shoulder_pan=-4.0)
        m = motor_metrics(meas, sim)
        self.assertEqual(m["worst_joint"], "shoulder_pan")
        self.assertAlmostEqual(m["max_error"], 4.0)
        self.assertAlmostEqual(m["rmse"], math.sqrt((9 + 16) / 6))
        self.assertAlmostEqual(m["residuals"]["elbow_flex"], 3.0)

    def test_ignores_missing_and_nonfinite(self):
        m = motor_metrics({"elbow_flex": float("nan"), "wrist_flex": 2.0}, {"elbow_flex": 0.0, "wrist_flex": 0.0})
        self.assertEqual(m["joints"], 1)
        self.assertEqual(motor_metrics({}, {})["rmse"], None)

    def test_velocity_estimator(self):
        v = VelocityEstimator()
        self.assertEqual(v.update({"a": 0.0}, 1.0), {})
        self.assertAlmostEqual(v.update({"a": 5.0}, 1.5)["a"], 10.0)
        self.assertEqual(v.update({"a": 9.0}, 1.5), {})  # repeated timestamp ignored


class CameraMetricTests(unittest.TestCase):
    def test_identical_masks_perfect(self):
        mask = render_planar_silhouette(demo_truth(1.0))
        r = silhouette_alignment(mask, mask)
        self.assertEqual(r["iou"], 1.0)
        self.assertEqual(r["centroid_offset_px"], 0.0)

    def test_offset_lowers_iou_and_reports_offset(self):
        pose = demo_truth(0.0)
        ref = render_planar_silhouette(pose)
        shifted = render_planar_silhouette(pose, offset=(6, 0))
        r = silhouette_alignment(shifted, ref)
        self.assertLess(r["iou"], 0.8)
        self.assertAlmostEqual(r["centroid_offset_px"], 6.0, delta=1.0)

    def test_shape_mismatch_and_empty(self):
        with self.assertRaises(ValueError):
            silhouette_alignment(np.zeros((2, 2), bool), np.zeros((3, 3), bool))
        self.assertIsNone(silhouette_alignment(np.zeros((4, 4), bool), np.zeros((4, 4), bool))["iou"])

    def test_fiducials(self):
        r = fiducial_residual({1: (10, 10), 2: (0, 0), 9: (5, 5)}, {1: (13, 14), 2: (0, 0)})
        self.assertEqual(r["matched"], 2)
        self.assertAlmostEqual(r["max_px"], 5.0)
        self.assertAlmostEqual(r["rmse_px"], math.sqrt(25 / 2))
        self.assertIsNone(fiducial_residual({}, {1: (0, 0)})["rmse_px"])

    def test_frame_to_mask(self):
        gray = np.array([[0, 200], [130, 10]], np.uint8)
        self.assertEqual(frame_to_mask(gray).tolist(), [[False, True], [True, False]])
        self.assertEqual(frame_to_mask(gray, invert=True).tolist(), [[True, False], [False, True]])


class FusionTests(unittest.TestCase):
    def setUp(self):
        self.clock = ManualClock(10.0)

    def streams(self, **kw):
        cam = kw.pop("camera", {})
        return (MockMotorStream(zero, self.clock, seed=1, **kw), MockCameraStream(zero, self.clock, seed=2, **cam))

    def test_deterministic_streams(self):
        a = MockMotorStream(demo_truth, ManualClock(1.0), seed=5)
        b = MockMotorStream(demo_truth, ManualClock(1.0), seed=5)
        self.assertEqual(a.read().positions_deg, b.read().positions_deg)

    def test_accurate_twin_scores_high_and_ok(self):
        monitor = AccuracyMonitor(clock=self.clock)
        snap = run(monitor, self.clock, *self.streams(), 30)
        self.assertEqual(snap.status, "ok")
        self.assertGreater(snap.score, 0.9)
        self.assertAlmostEqual(sum(snap.weights.values()), 1.0)
        self.assertEqual(snap.alerts, ())
        self.assertLess(snap.latency["motor_age_s"], 1e-9)

    def test_biased_motor_lowers_score_and_alerts(self):
        monitor = AccuracyMonitor(clock=self.clock)
        motor, cam = self.streams(bias_deg={"elbow_flex": 30.0})
        snap = run(monitor, self.clock, motor, cam, 10)
        codes = {a.code for a in snap.alerts}
        self.assertIn("motor_drift", codes)
        self.assertIn("joint_outlier", codes)
        self.assertEqual(snap.status, "critical")
        self.assertEqual(snap.motor["worst_joint"], "elbow_flex")
        self.assertLess(snap.motor_score, 0.7)
        self.assertGreater(snap.camera_score, 0.9)

    def test_camera_misalignment_alert(self):
        monitor = AccuracyMonitor(clock=self.clock)
        motor, cam = self.streams(camera=dict(offset_px=(25, 10)))
        snap = run(monitor, self.clock, motor, cam, 10)
        self.assertIn("camera_misalignment", {a.code for a in snap.alerts})
        self.assertLess(snap.camera_score, 0.5)
        self.assertGreater(snap.motor_score, 0.9)

    def test_drift_rising_detected_before_threshold(self):
        t = Thresholds(rmse_warn_deg=50, drift_slope_deg_per_s=0.5)
        monitor = AccuracyMonitor(t, self.clock)
        motor, cam = self.streams(drift_deg_per_s=2.0)
        snap = run(monitor, self.clock, motor, cam, 60)
        self.assertIn("drift_rising", {a.code for a in snap.alerts})
        self.assertNotIn("motor_drift", {a.code for a in snap.alerts})

    def test_stale_camera_degrades_to_motor_only(self):
        monitor = AccuracyMonitor(clock=self.clock)
        motor, cam = self.streams()
        run(monitor, self.clock, motor, cam, 5)
        cam.frozen = True
        last = None
        for _ in range(60):
            self.clock.advance(1 / 30)
            last = monitor.update(motor.read(), SimPose(zero(0), self.clock()), cam.read())
        self.assertIsNotNone(last.score)
        self.assertEqual(set(last.weights), {"motor"})
        self.assertEqual({a.code for a in last.alerts}, {"camera_stale"})
        self.assertEqual(last.status, "warning")

    def test_stale_motor_alert_with_old_sample(self):
        monitor = AccuracyMonitor(clock=self.clock)
        motor, cam = self.streams()
        old = motor.read()
        snap = None
        for _ in range(6):
            self.clock.advance(1.0)
            snap = monitor.update(old, SimPose(zero(0), self.clock()), cam.read())
        self.assertIn("motor_stale", {a.code for a in snap.alerts})
        self.assertIsNone(snap.motor)
        self.assertIn("sync_skew", {a.code for a in snap.alerts})
        self.assertEqual(set(snap.weights), {"camera"})

    def test_single_channel_without_alert_is_degraded(self):
        monitor = AccuracyMonitor(clock=self.clock)
        motor, _ = self.streams()
        snap = None
        for _ in range(10):
            self.clock.advance(1 / 30)
            snap = monitor.update(motor.read(), SimPose(zero(0), self.clock()), None)
        self.assertEqual(snap.status, "degraded")

    def test_no_data(self):
        snap = AccuracyMonitor(clock=self.clock).update()
        self.assertEqual(snap.status, "no-data")
        self.assertIsNone(snap.score)

    def test_alert_hysteresis_clears_after_recovery(self):
        monitor = AccuracyMonitor(clock=self.clock)
        motor, cam = self.streams(bias_deg={"elbow_flex": 30.0})
        snap = run(monitor, self.clock, motor, cam, 6)
        self.assertTrue(snap.alerts)
        motor.bias.clear()
        snap = run(monitor, self.clock, motor, cam, 80)
        self.assertEqual(snap.alerts, ())
        self.assertEqual(snap.status, "ok")

    def test_single_blip_does_not_alert(self):
        monitor = AccuracyMonitor(clock=self.clock)
        motor, cam = self.streams()
        run(monitor, self.clock, motor, cam, 5)
        motor.bias["elbow_flex"] = 40.0
        snap = run(monitor, self.clock, motor, cam, 1)
        self.assertNotIn("joint_outlier", {a.code for a in snap.alerts})

    def test_fiducials_contribute_to_camera_score(self):
        monitor = AccuracyMonitor(clock=self.clock)
        mask = render_planar_silhouette(zero(0))
        self.clock.advance(.1)
        frame = CameraFrame(mask, self.clock(), 1, {1: (20, 20)})
        snap = monitor.update(None, SimPose(zero(0), self.clock()), frame, projected_fiducials={1: (20, 26)})
        self.assertEqual(snap.camera["fiducial"]["rmse_px"], 6.0)
        self.assertAlmostEqual(snap.camera_score, (1.0 + 0.5) / 2)

    def test_snapshot_serialises(self):
        import json
        monitor = AccuracyMonitor(clock=self.clock)
        snap = run(monitor, self.clock, *self.streams(), 3)
        self.assertEqual(json.loads(json.dumps(snap.to_dict(), default=float))["status"], snap.status)


class AccuracyUiTests(unittest.TestCase):
    def test_dialog_state_updates_and_indicator(self):
        from lertx.accuracy_ui import MockFeed, build_accuracy_dialog
        from lertx.ui import build_application
        build_application([])
        seen = []
        feed = MockFeed(seed=3, bias_deg={"wrist_flex": 25.0})
        dialog = build_accuracy_dialog(feed, None, lambda c, t, s: seen.append((c, t)), interval_ms=10**6)
        try:
            self.assertIn("SIMULATED", dialog.windowTitle())
            for _ in range(8):
                dialog.poll()
            self.assertIn("motor_drift", dialog.state["alerts"])
            self.assertEqual(dialog.state["status"], "critical")
            self.assertIn("OUT OF SYNC", dialog.indicator.text())
            self.assertIn("wrist_flex", dialog.summary.text())
            self.assertEqual(dialog.alert_list.count(), len(dialog.state["alerts"]))
            self.assertIn("IoU", dialog.camera_label.text())
            self.assertIn("OUT OF SYNC", seen[-1][1])
            dialog.freeze_motor.setChecked(True)
            for _ in range(40):
                dialog.poll()
            self.assertIn("motor_stale", dialog.state["alerts"])
            self.assertEqual(dialog.joint_labels["wrist_flex", 1].text(), "—")
        finally:
            dialog.close()
            dialog.deleteLater()

    def test_healthy_dialog_is_ok(self):
        from lertx.accuracy_ui import MockFeed, build_accuracy_dialog
        from lertx.ui import build_application
        build_application([])
        dialog = build_accuracy_dialog(MockFeed(seed=1), None, interval_ms=10**6)
        try:
            for _ in range(10):
                dialog.poll()
            self.assertEqual(dialog.state["status"], "ok")
            self.assertIn("ACCURATE", dialog.state["indicator"])
        finally:
            dialog.close()


if __name__ == "__main__":
    unittest.main()
