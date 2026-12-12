"""Read-only physical-vs-simulation accuracy monitoring.

Fuses two independent sensor channels against the active digital twin:

* motor servo feedback  -> per-joint angular residuals, RMSE, max error, velocity residuals
* camera frames         -> silhouette IoU / centroid offset and optional fiducial pixel residuals

This module never writes to hardware: it consumes immutable samples, and the
deterministic mock streams below let every code path run headless in CI.
Angles are degrees at this boundary (the live adapter converts the twin's radians).
"""
from __future__ import annotations

import math
import random
from collections import deque
from dataclasses import dataclass, field

import numpy as np

JOINTS = ("shoulder_pan", "shoulder_lift", "elbow_flex", "wrist_flex", "wrist_roll", "gripper")
SEVERITIES = ("warning", "critical")


class ManualClock:
    """Deterministic clock for tests and mock streams."""
    def __init__(self, start=0.0):
        self.now = float(start)

    def __call__(self):
        return self.now

    def advance(self, dt):
        self.now += dt
        return self.now


def _finite(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


@dataclass(frozen=True)
class MotorReading:
    positions_deg: dict
    timestamp: float
    sequence: int = 0


@dataclass(frozen=True)
class SimPose:
    positions_deg: dict
    timestamp: float


@dataclass(frozen=True)
class CameraFrame:
    """A foreground mask (bool HxW) and optional detected fiducials {id: (x, y)} in pixels."""
    mask: np.ndarray
    timestamp: float
    sequence: int = 0
    fiducials: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Thresholds:
    stale_after: float = 0.5          # seconds before a channel stops contributing
    skew_warn: float = 0.25           # motor-vs-twin timestamp skew considered unsynchronised
    rmse_warn_deg: float = 3.0
    rmse_crit_deg: float = 8.0
    joint_max_warn_deg: float = 10.0
    rmse_full_scale_deg: float = 15.0  # RMSE at which the motor score reaches 0
    iou_warn: float = 0.6
    iou_crit: float = 0.3
    fiducial_tol_px: float = 6.0
    drift_slope_deg_per_s: float = 0.5
    motor_weight: float = 0.6
    camera_weight: float = 0.4
    window: int = 20
    confirm: int = 3                  # consecutive violating updates before an alert raises
    clear: int = 3                    # consecutive clean updates before it clears


@dataclass(frozen=True)
class Alert:
    code: str
    severity: str
    message: str
    since: float


# ---------------------------------------------------------------- motor metrics

def motor_metrics(measured, simulated, joints=JOINTS):
    """Per-joint residuals (measured - simulated, degrees) plus RMSE / max error."""
    residuals = {}
    for name in joints:
        a, b = measured.get(name), simulated.get(name)
        if _finite(a) and _finite(b):
            residuals[name] = float(a) - float(b)
    if not residuals:
        return dict(residuals={}, rmse=None, max_error=None, worst_joint=None, joints=0)
    worst = max(residuals, key=lambda n: abs(residuals[n]))
    rmse = math.sqrt(sum(r * r for r in residuals.values()) / len(residuals))
    return dict(residuals=residuals, rmse=rmse, max_error=abs(residuals[worst]),
                worst_joint=worst, joints=len(residuals))


class VelocityEstimator:
    """Finite-difference joint velocity (deg/s); ignores repeated or out-of-order samples."""
    def __init__(self):
        self.last = None

    def update(self, positions, timestamp):
        previous, self.last = self.last, (dict(positions), timestamp)
        if previous is None or timestamp <= previous[1]:
            if previous is not None:
                self.last = previous
            return {}
        dt = timestamp - previous[1]
        return {n: (v - previous[0][n]) / dt for n, v in positions.items()
                if n in previous[0] and _finite(v) and _finite(previous[0][n])}

    def reset(self):
        self.last = None


# ---------------------------------------------------------------- camera metrics

def frame_to_mask(gray, threshold=128, invert=False):
    """Coarse foreground segmentation of a grayscale array (any numeric dtype)."""
    arr = np.asarray(gray)
    if arr.ndim == 3:
        arr = arr[..., :3].mean(axis=2)
    mask = arr >= threshold
    return ~mask if invert else mask


def _centroid(mask):
    ys, xs = np.nonzero(mask)
    return (float(xs.mean()), float(ys.mean())) if len(xs) else None


def silhouette_alignment(observed, reference):
    """IoU, centroid offset (pixels) and area ratio between two same-shape bool masks."""
    observed, reference = np.asarray(observed, bool), np.asarray(reference, bool)
    if observed.shape != reference.shape:
        raise ValueError("Silhouette masks must have the same shape")
    union = int(np.logical_or(observed, reference).sum())
    if union == 0 or not reference.any():
        return dict(iou=None, centroid_offset_px=None, area_ratio=None)
    inter = int(np.logical_and(observed, reference).sum())
    co, cr = _centroid(observed), _centroid(reference)
    offset = math.hypot(co[0] - cr[0], co[1] - cr[1]) if co else None
    return dict(iou=inter / union, centroid_offset_px=offset,
                area_ratio=float(observed.sum()) / float(reference.sum()))


def fiducial_residual(detected, projected):
    """Pixel residuals between detected fiducials and the twin's projection of them."""
    shared = [k for k in projected if k in detected]
    if not shared:
        return dict(rmse_px=None, max_px=None, per_marker={}, matched=0)
    per = {k: math.hypot(detected[k][0] - projected[k][0], detected[k][1] - projected[k][1]) for k in shared}
    return dict(rmse_px=math.sqrt(sum(v * v for v in per.values()) / len(per)),
                max_px=max(per.values()), per_marker=per, matched=len(per))


def render_planar_silhouette(positions_deg, shape=(96, 128), offset=(0.0, 0.0), thickness=3):
    """Deterministic side-view stick silhouette of the arm (twin projection approximation).

    Uses shoulder_lift, elbow_flex and wrist_flex as a planar chain; pan only foreshortens it.
    It is an approximation intended for relative alignment scoring, not metrology.
    """
    h, w = shape
    mask = np.zeros(shape, bool)
    scale = h / 3.0
    lengths = (1.0, 1.0, 0.5)
    pan = math.radians(positions_deg.get("shoulder_pan", 0.0) or 0.0)
    fore = max(0.2, abs(math.cos(pan)))
    x, y = w * 0.35 + offset[0], h * 0.9 + offset[1]
    angle = 0.0
    points = [(x, y)]
    for name, length in zip(("shoulder_lift", "elbow_flex", "wrist_flex"), lengths):
        angle += math.radians(positions_deg.get(name, 0.0) or 0.0)
        x += length * scale * fore * math.cos(angle - math.pi / 2 + math.pi / 4)
        y += length * scale * math.sin(angle - math.pi / 2 + math.pi / 4)
        points.append((x, y))
    yy, xx = np.mgrid[0:h, 0:w]
    for (x0, y0), (x1, y1) in zip(points, points[1:]):
        steps = max(2, int(math.hypot(x1 - x0, y1 - y0)))
        for t in np.linspace(0, 1, steps):
            cx, cy = x0 + (x1 - x0) * t, y0 + (y1 - y0) * t
            mask |= (xx - cx) ** 2 + (yy - cy) ** 2 <= thickness ** 2
    return mask


# ---------------------------------------------------------------- alerts

class _Latch:
    def __init__(self, confirm, clear):
        self.confirm, self.clear = confirm, clear
        self.on = False
        self.hits = self.misses = 0
        self.severity = "warning"
        self.since = 0.0
        self.message = ""

    def feed(self, active, severity, message, now):
        if active:
            self.hits, self.misses = self.hits + 1, 0
            self.severity, self.message = severity, message
            if not self.on and self.hits >= self.confirm:
                self.on, self.since = True, now
        else:
            self.misses, self.hits = self.misses + 1, 0
            if self.on and self.misses >= self.clear:
                self.on = False


class DriftAlerts:
    """Debounced alert state machine; consecutive-update hysteresis avoids flapping."""
    CODES = ("motor_drift", "joint_outlier", "drift_rising", "camera_misalignment",
             "motor_stale", "camera_stale", "sync_skew")

    def __init__(self, thresholds):
        self.t = thresholds
        self.latches = {c: _Latch(thresholds.confirm, thresholds.clear) for c in self.CODES}
        self.rmse_history = deque(maxlen=thresholds.window)

    def update(self, now, motor, camera, motor_age, camera_age, skew, motor_seen, camera_seen):
        t, L = self.t, self.latches
        rmse = motor["rmse"] if motor else None
        if rmse is not None:
            self.rmse_history.append((now, rmse))
        mean = (sum(r for _, r in self.rmse_history) / len(self.rmse_history)) if self.rmse_history else None
        crit = mean is not None and mean >= t.rmse_crit_deg
        L["motor_drift"].feed(mean is not None and mean >= t.rmse_warn_deg,
                              "critical" if crit else "warning",
                              f"Joint RMSE {mean:.1f}° vs twin" if mean is not None else "", now)
        mx = motor["max_error"] if motor else None
        L["joint_outlier"].feed(mx is not None and mx >= t.joint_max_warn_deg, "warning",
                                f"{motor['worst_joint']} off by {mx:.1f}°" if mx is not None else "", now)
        slope = self._slope()
        L["drift_rising"].feed(slope is not None and slope >= t.drift_slope_deg_per_s, "warning",
                               f"Error growing {slope:.2f}°/s" if slope is not None else "", now)
        iou = camera["silhouette"]["iou"] if camera and camera.get("silhouette") else None
        L["camera_misalignment"].feed(iou is not None and iou < t.iou_warn,
                                      "critical" if iou is not None and iou < t.iou_crit else "warning",
                                      f"Camera silhouette IoU {iou:.2f}" if iou is not None else "", now)
        L["motor_stale"].feed(motor_seen and motor_age is not None and motor_age >= t.stale_after, "warning",
                              f"Motor feedback stale ({motor_age:.2f}s)" if motor_age is not None else "", now)
        L["camera_stale"].feed(camera_seen and camera_age is not None and camera_age >= t.stale_after, "warning",
                               f"Camera frames stale ({camera_age:.2f}s)" if camera_age is not None else "", now)
        L["sync_skew"].feed(skew is not None and skew > t.skew_warn, "warning",
                            f"Sensor/twin skew {skew * 1000:.0f} ms" if skew is not None else "", now)
        return self.active()

    def _slope(self):
        h = self.rmse_history
        if len(h) < max(5, self.t.window // 2):
            return None
        ts = np.array([p[0] for p in h]); rs = np.array([p[1] for p in h])
        if np.ptp(ts) <= 0:
            return None
        return float(np.polyfit(ts - ts[0], rs, 1)[0])

    def active(self):
        return tuple(Alert(c, l.severity, l.message, l.since) for c, l in self.latches.items() if l.on)


# ---------------------------------------------------------------- monitor

@dataclass(frozen=True)
class AccuracySnapshot:
    status: str                 # no-data | ok | degraded | warning | critical
    score: float | None         # fused accuracy 0..1
    motor_score: float | None
    camera_score: float | None
    weights: dict
    motor: dict | None
    camera: dict | None
    latency: dict
    alerts: tuple
    timestamp: float

    def to_dict(self):
        d = dict(self.__dict__)
        d["alerts"] = [a.__dict__ for a in self.alerts]
        return d


class AccuracyMonitor:
    def __init__(self, thresholds=None, clock=None):
        import time
        self.t = thresholds or Thresholds()
        self.clock = clock or time.monotonic
        self.alerts = DriftAlerts(self.t)
        self.velocity = VelocityEstimator()
        self.sim_velocity = VelocityEstimator()
        self.history = deque(maxlen=200)
        self.latest = None
        self.last_motor = self.last_camera = None

    def reset(self):
        self.__init__(self.t, self.clock)

    def update(self, motor=None, sim=None, camera=None, sim_mask=None, projected_fiducials=None):
        t, now = self.t, self.clock()
        # A silent stream (None) keeps its last sample so staleness is measured, not hidden.
        motor = self.last_motor = motor if motor is not None else self.last_motor
        camera = self.last_camera = camera if camera is not None else self.last_camera
        motor_m = camera_m = None
        motor_age = camera_age = skew = None
        if motor is not None:
            motor_age = max(0.0, now - motor.timestamp)
        if camera is not None:
            camera_age = max(0.0, now - camera.timestamp)
        motor_fresh = motor is not None and sim is not None and motor_age < t.stale_after
        if motor is not None and sim is not None:
            skew = abs(motor.timestamp - sim.timestamp)
        if motor_fresh:
            motor_m = motor_metrics(motor.positions_deg, sim.positions_deg)
            mv = self.velocity.update(motor.positions_deg, motor.timestamp)
            sv = self.sim_velocity.update(sim.positions_deg, sim.timestamp)
            motor_m["velocity_deg_s"] = mv
            motor_m["velocity_residual_deg_s"] = {n: mv[n] - sv[n] for n in mv if n in sv}
            if motor_m["rmse"] is None:
                motor_m = None
        if camera is not None and sim is not None and camera_age < t.stale_after:
            reference = sim_mask if sim_mask is not None else render_planar_silhouette(sim.positions_deg, camera.mask.shape)
            camera_m = dict(silhouette=silhouette_alignment(camera.mask, reference), fiducial=None)
            if camera.fiducials and projected_fiducials:
                camera_m["fiducial"] = fiducial_residual(camera.fiducials, projected_fiducials)
        motor_score = None if motor_m is None else max(0.0, 1.0 - motor_m["rmse"] / t.rmse_full_scale_deg)
        camera_score = self._camera_score(camera_m)
        weights, parts = {}, []
        for key, score, base, age in (("motor", motor_score, t.motor_weight, motor_age),
                                      ("camera", camera_score, t.camera_weight, camera_age)):
            if score is not None:
                w = base * max(0.0, 1.0 - age / t.stale_after * 0.5)   # fresher data weighs more
                weights[key] = w
                parts.append((w, score))
        total = sum(w for w, _ in parts)
        fused = sum(w * s for w, s in parts) / total if total > 0 else None
        if total > 0:
            weights = {k: v / total for k, v in weights.items()}
        alerts = self.alerts.update(now, motor_m, camera_m, motor_age, camera_age, skew,
                                    motor is not None, camera is not None)
        if fused is None:
            status = "no-data"
        elif any(a.severity == "critical" for a in alerts):
            status = "critical"
        elif alerts:
            status = "warning"
        elif len(parts) < 2:
            status = "degraded"
        else:
            status = "ok"
        snap = AccuracySnapshot(status, fused, motor_score, camera_score, weights, motor_m, camera_m,
                                dict(motor_age_s=motor_age, camera_age_s=camera_age, skew_s=skew),
                                alerts, now)
        self.latest = snap
        self.history.append((now, fused, status))
        return snap

    def _camera_score(self, camera):
        if not camera:
            return None
        scores = []
        iou = camera["silhouette"]["iou"]
        if iou is not None:
            scores.append(iou)
        fid = camera.get("fiducial")
        if fid and fid["rmse_px"] is not None:
            scores.append(1.0 / (1.0 + fid["rmse_px"] / self.t.fiducial_tol_px))
        return sum(scores) / len(scores) if scores else None


# ---------------------------------------------------------------- deterministic mock streams

class MockMotorStream:
    """Synthetic servo feedback: truth + fixed bias + linear drift + seeded noise. Read-only."""
    def __init__(self, truth, clock, seed=0, noise_deg=0.2, bias_deg=None, drift_deg_per_s=0.0, rate_hz=30.0):
        self.truth, self.clock = truth, clock
        self.rng = random.Random(seed)
        self.noise, self.bias = noise_deg, dict(bias_deg or {})
        self.drift, self.rate = drift_deg_per_s, rate_hz
        self.frozen = False
        self.sequence = 0
        self.t0 = clock()

    def read(self):
        if self.frozen:
            return None
        now = self.clock()
        truth = self.truth(now)
        drift = self.drift * (now - self.t0)
        self.sequence += 1
        pos = {n: v + self.bias.get(n, 0.0) + drift + self.rng.gauss(0, self.noise) for n, v in truth.items()}
        return MotorReading(pos, now, self.sequence)


class MockCameraStream:
    """Synthetic camera: renders the true pose with pixel offset/drift and seeded jitter."""
    def __init__(self, truth, clock, seed=0, shape=(96, 128), offset_px=(0.0, 0.0), drift_px_per_s=0.0, jitter_px=0.0):
        self.truth, self.clock, self.shape = truth, clock, shape
        self.rng = random.Random(seed)
        self.offset, self.drift, self.jitter = offset_px, drift_px_per_s, jitter_px
        self.frozen = False
        self.sequence = 0
        self.t0 = clock()

    def read(self):
        if self.frozen:
            return None
        now = self.clock()
        d = self.drift * (now - self.t0)
        off = (self.offset[0] + d + self.rng.gauss(0, self.jitter), self.offset[1] + self.rng.gauss(0, self.jitter))
        self.sequence += 1
        return CameraFrame(render_planar_silhouette(self.truth(now), self.shape, off), now, self.sequence)


def demo_truth(t):
    """Smooth deterministic pose trajectory used by the mock feed."""
    return {n: 20.0 * math.sin(0.5 * t + i) for i, n in enumerate(JOINTS)}
