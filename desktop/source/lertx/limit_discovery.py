"""Automatic joint-limit discovery from motor sensor feedback alone.

An alternative to the guided, hand-positioned calibration wizard. Each joint is
driven slowly toward one end of travel under a bounded torque limit and speed
until the servo's own feedback shows contact, then backed off by a safety margin:

* position stall        - the goal leads the measured position but progress stops
* velocity drop         - measured velocity collapses below the commanded speed
* load / current        - sustained effort above a contact threshold

Independent emergency checks (effort ceiling, temperature, tracking error,
unexpected torque loss, travel cap, timeout, read failure, operator abort)
release torque and abort the run. Nothing here writes EEPROM: results are saved
as a separate, provenance-tagged calibration run that never replaces a manual
calibration unless the operator explicitly activates it (and can roll back).
No Qt imports; deterministic simulated servos make every path testable.
"""
from __future__ import annotations

import json
import os
import random
import threading
import time
from collections import deque
from dataclasses import asdict, dataclass
from pathlib import Path

from .hardware_calibration import Calibration, save_binding
from .robot import JOINT_NAMES
from .setup_calibration import RangeCapture, save_json

# Hard ceilings mirror the reviewed register contract in usb_bus.WRITABLE.
MAX_SPEED = 100          # ticks/s (HardwareSession.SPEED)
MAX_TORQUE_LIMIT = 300   # register 48 upper bound (30% of rated torque)
MAX_ABORT_LOAD = 300     # |load| in 0.1 % units; the default 260 may only be tightened
MAX_ABORT_CURRENT = 500  # raw current counts
MAX_ABORT_TEMPERATURE = 59   # usb_bus.sample_motor faults at 60 C
MAX_LEAD_LIMIT = 200     # ticks of goal-vs-position tracking error
ARM_PHRASE = 'ARM'
AUTO, MANUAL = 'auto-discovered', 'manual-guided'
STATES = ('idle', 'armed', 'running', 'done', 'aborted', 'failed')


class ProbeAborted(Exception):
    """Safety abort: torque has been released. `.code` is a stable machine-readable reason."""

    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class ProbeSettings:
    speed: float = 60.            # commanded ticks/s while probing
    torque_limit: int = 200       # servo torque cap written before torque-on (1..300)
    period: float = .05
    # contact detection
    contact_load: int = 140       # |load| (0.1 %) sustained for `sustain` samples
    contact_current: int = 200    # raw current counts sustained for `sustain` samples
    sustain: int = 3
    stall_window: float = .5      # s
    stall_progress: float = 4.    # ticks of progress over the window counted as stalled
    stall_lead: float = 18.       # goal must lead position by this many ticks
    velocity_drop: float = .2     # fraction of commanded speed
    velocity_window: float = .4
    backoff_margin: int = 40      # ticks kept clear of the detected contact
    # emergency abort
    abort_load: int = 260
    abort_current: int = 450
    abort_temperature: int = 55
    max_lead: float = 90.         # goal-vs-position tracking error without contact
    max_travel: int = 2400        # ticks per direction from the start position
    min_span: int = 100
    sweep_timeout_margin: float = 6.
    settle_tolerance: int = 8
    settle_timeout: float = 3.

    def __post_init__(self):
        if not 0 < self.speed <= MAX_SPEED:
            raise ValueError(f'speed must be within 1..{MAX_SPEED} ticks/s')
        if not 1 <= self.torque_limit <= MAX_TORQUE_LIMIT:
            raise ValueError(f'torque_limit must be within 1..{MAX_TORQUE_LIMIT}')
        if not 0 < self.period <= .1 or self.sustain < 1 or not 0 < self.max_travel <= 4095:
            raise ValueError('invalid probe timing or travel bound')
        if not 8 <= self.backoff_margin <= 400:
            raise ValueError('backoff_margin must be within 8..400 ticks')
        if not 0 < self.contact_load < self.abort_load or not 0 < self.contact_current < self.abort_current:
            raise ValueError('contact thresholds must be positive and stay below emergency abort thresholds')
        # The emergency ceilings may be tightened but never relaxed past the hardware-reviewed maxima.
        if self.abort_load > MAX_ABORT_LOAD or self.abort_current > MAX_ABORT_CURRENT:
            raise ValueError(f'abort_load/abort_current may not exceed {MAX_ABORT_LOAD}/{MAX_ABORT_CURRENT}')
        if not 0 < self.abort_temperature <= MAX_ABORT_TEMPERATURE:
            raise ValueError(f'abort_temperature must be within 1..{MAX_ABORT_TEMPERATURE} C')
        if not 0 < self.max_lead <= MAX_LEAD_LIMIT:
            raise ValueError(f'max_lead must be within 1..{MAX_LEAD_LIMIT} ticks')
        if not 0 < self.sweep_timeout_margin <= 30 or not 0 < self.settle_timeout <= 10:
            raise ValueError('sweep_timeout_margin must be within 1..30 s and settle_timeout within 1..10 s')


# ---------------------------------------------------------------- servo I/O

class SimServo:
    """Deterministic physical-ish model of one position-mode servo with hard stops.

    `soft_stop` caps blocked load below the contact threshold so only stall /
    velocity detection can see the stop; the other switches inject faults.
    """

    def __init__(self, low=500, high=3500, start=2000, *, clock, soft_stop=False, noise=0, seed=0,
                 stop_load=None, base_load=40, unbounded=False, fail_read_after=None,
                 overheat_after=None, torque_loss_after=None, motion_scale=1., stiffness=12):
        self.clock = clock
        self.low, self.high = (-10**6, 10**6) if unbounded else (low, high)
        self.position = float(start)
        self.velocity = 0.
        self.goal = int(start)
        self.torque = False
        self.speed_limit = 100
        self.torque_limit = 0
        self.soft_stop = soft_stop
        self.stop_load = stop_load
        self.base_load = base_load
        self.noise = noise
        self.rng = random.Random(seed)
        self.reads = 0
        self.fail_read_after, self.overheat_after, self.torque_loss_after = fail_read_after, overheat_after, torque_loss_after
        self.motion_scale, self.stiffness = motion_scale, stiffness
        self.blocked = 0
        self.writes = []
        self.load = 0

    def advance(self, dt):
        self.blocked = 0
        if not self.torque:
            self.velocity, self.load = 0., 0
            return
        error = self.goal - self.position
        step = max(-self.speed_limit * dt, min(self.speed_limit * dt, error)) * self.motion_scale
        new = self.position + step
        clamped = max(self.low, min(self.high, new))
        if clamped != new:
            self.blocked = 1 if new > clamped else -1
        self.velocity = (clamped - self.position) / dt
        self.position = clamped
        pushing = abs(self.goal - self.position)
        if self.blocked:
            ceiling = self.stop_load if self.stop_load is not None else (self.torque_limit if not self.soft_stop else self.base_load // 2)
            self.load = int(min(ceiling, self.torque_limit, pushing * self.stiffness + self.base_load))
        else:
            self.load = int(self.base_load if abs(self.velocity) > 1 else 5)
        if self.goal < self.position:
            self.load = -self.load

    def read(self):
        self.reads += 1
        if self.fail_read_after is not None and self.reads > self.fail_read_after:
            raise ConnectionError('simulated servo read failure')
        if self.torque_loss_after is not None and self.reads > self.torque_loss_after:
            self.torque = False
        jitter = self.rng.randint(-self.noise, self.noise) if self.noise else 0
        hot = self.overheat_after is not None and self.reads > self.overheat_after
        return dict(position=int(round(self.position)) + jitter, velocity=int(round(self.velocity)), load=self.load,
                    current=abs(self.load) * 8 // 10 + 12, torque=self.torque, temperature=62 if hot else 31, voltage=7.4)

    def configure(self, speed, torque_limit):
        self.speed_limit, self.torque_limit = speed, torque_limit
        self.writes.append(('configure', speed, torque_limit))

    def enable(self, goal):
        self.goal, self.torque = int(goal), True
        self.writes.append(('enable', int(goal)))

    def set_goal(self, goal):
        if not self.torque:
            raise ConnectionError('torque is off')
        self.goal = int(goal)
        self.writes.append(('goal', int(goal)))

    def release(self):
        self.torque = False
        self.writes.append(('release',))


class SimArm:
    """Six SimServos on one shared manual clock, so `sleep` advances every joint."""

    def __init__(self, ranges=None, **kwargs):
        self.now = 0.
        ranges = ranges or {}
        self.servos = {n: SimServo(*ranges.get(n, (500, 3500)), start=sum(ranges.get(n, (500, 3500))) // 2,
                                   clock=self.clock, **kwargs.get(n, {})) for n in JOINT_NAMES}

    def clock(self):
        return self.now

    def sleep(self, dt):
        self.now += dt
        for servo in self.servos.values():
            servo.advance(dt)


class BusServo:
    """One motor on a FeetechBus restricted to the reviewed, bounded register writes."""

    def __init__(self, bus, motor):
        self.bus, self.motor = bus, motor

    def read(self):
        return self.bus.sample_motor(self.motor)

    def configure(self, speed, torque_limit):
        self.bus.write(self.motor, 46, int(speed))
        self.bus.write(self.motor, 41, 10)
        self.bus.write(self.motor, 48, int(torque_limit))

    def enable(self, goal):
        self.bus.write(self.motor, 42, int(goal))
        self.bus.write(self.motor, 40, 1)

    def set_goal(self, goal):
        self.bus.write(self.motor, 42, int(goal))

    def release(self):
        self.bus.write(self.motor, 40, 0)


def open_live_servos(candidate, *, bus_factory=None, verify=None):
    """Claim the serial port and return (servos by joint name, register metadata, close()).

    Refuses a port that a HardwareSession already owns; disconnect it first.
    """
    from . import hardware
    from .usb_bus import FeetechBus, port_key, verify_attachment
    (verify or verify_attachment)(candidate)
    key = port_key(candidate.port)
    with hardware._PORT_LOCK:
        if key in hardware._PORTS:
            raise ValueError('This serial port already has a hardware owner; disconnect it in the Hardware panel first')
        hardware._PORTS.add(key)
    bus = None
    try:
        bus = (bus_factory or FeetechBus)(candidate.port)
        metadata = bus.open()
        if any(m['torque'] for m in (bus.sample_motor(i) for i in metadata)):
            raise ValueError('Support the arm and release torque on all motors before discovery')
    except Exception:
        if bus:
            bus.close()
        with hardware._PORT_LOCK:
            hardware._PORTS.discard(key)
        raise

    def close():
        try:
            bus.close()
        finally:
            with hardware._PORT_LOCK:
                hardware._PORTS.discard(key)
    return {n: BusServo(bus, i) for i, n in enumerate(JOINT_NAMES, 1)}, metadata, close


# ---------------------------------------------------------------- probing

@dataclass
class Contact:
    position: int
    reasons: list
    load: int
    current: int
    travel: int
    bounded_by: str = 'contact'    # contact | travel-cap | encoder-end
    limit: int = 0
    backoff_complete: bool = True


@dataclass
class JointResult:
    name: str
    start: int
    lower: Contact
    upper: Contact

    @property
    def bounded(self):
        return self.lower.bounded_by == self.upper.bounded_by == 'encoder-end'

    @property
    def range(self):
        return (0, 4095) if self.bounded else (self.lower.limit, self.upper.limit)


class LimitProbe:
    """Probe the lower and upper limit of one joint using sensor feedback only."""

    def __init__(self, name, servo, settings=None, *, clock, sleep, abort=None, on_sample=None):
        self.name, self.servo = name, servo
        self.s = settings or ProbeSettings()
        self.clock, self.sleep = clock, sleep
        self.abort = abort or threading.Event()
        self.on_sample = on_sample or (lambda *_: None)
        self.armed_torque = False

    # -- safety -----------------------------------------------------------
    def _fail(self, code, message):
        self.emergency_release()
        raise ProbeAborted(code, f'{self.name}: {message}')

    def emergency_release(self):
        errors = []
        try:
            self.servo.release()
        except Exception as exc:  # never mask the abort; surface the unconfirmed stop
            errors.append(str(exc))
        self.armed_torque = False
        return not errors

    def _read(self):
        if self.abort.is_set():
            self._fail('operator-abort', 'emergency stop requested; torque released')
        try:
            sample = self.servo.read()
        except Exception as exc:
            self._fail('read-failure', f'lost feedback ({exc}); torque release requested')
        s = self.s
        if self.armed_torque and not sample['torque']:
            self._fail('torque-lost', 'motor torque dropped unexpectedly')
        if abs(sample['load']) >= s.abort_load or sample['current'] >= s.abort_current:
            self._fail('effort-ceiling', f"effort {sample['load']}/{sample['current']} exceeded emergency ceiling")
        if sample['temperature'] >= s.abort_temperature:
            self._fail('over-temperature', f"{sample['temperature']} C reached the {s.abort_temperature} C limit")
        return sample

    # -- one sweep --------------------------------------------------------
    def sweep(self, direction):
        s = self.s
        sample = self._read()
        start = sample['position']
        goal = float(start)
        history = deque()
        slow_since = None
        hot = 0
        moving_seen = False
        deadline = self.clock() + s.max_travel / s.speed * 1.5 + s.sweep_timeout_margin
        last = self.clock()
        while True:
            self.sleep(s.period)
            now = self.clock()
            dt = max(0., min(now - last, .1))
            last = now
            sample = self._read()
            pos = sample['position']
            travel = direction * (pos - start)
            goal = max(0., min(4095., goal + direction * s.speed * dt))
            self.servo.set_goal(round(goal))
            lead = direction * (goal - pos)
            history.append((now, pos))
            while len(history) > 1 and now - history[1][0] >= s.stall_window:
                history.popleft()
            self.on_sample(self.name, direction, sample, dict(travel=travel, lead=lead, goal=round(goal)))
            reasons = []
            effort = abs(sample['load']) >= s.contact_load or sample['current'] >= s.contact_current
            hot = hot + 1 if effort else 0
            if hot >= s.sustain:
                reasons.append('load' if abs(sample['load']) >= s.contact_load else 'current')
            if (len(history) > 1 and now - history[0][0] >= s.stall_window * .9 and lead >= s.stall_lead
                    and direction * (pos - history[0][1]) < s.stall_progress):
                reasons.append('stall')
            along = direction * sample['velocity']
            moving_seen = moving_seen or along >= .6 * s.speed
            if moving_seen and lead >= s.stall_lead / 2 and along < s.velocity_drop * s.speed:
                slow_since = slow_since if slow_since is not None else now
                if now - slow_since >= s.velocity_window:
                    reasons.append('velocity-drop')
            else:
                slow_since = None
            if reasons:
                return Contact(pos, reasons, sample['load'], sample['current'], travel)
            if lead > s.max_lead:
                self._fail('tracking-error', f'goal leads position by {lead:.0f} ticks without a detected contact')
            if goal in (0., 4095.) and abs(pos - goal) <= s.settle_tolerance:
                return Contact(pos, [], sample['load'], sample['current'], travel, 'encoder-end')
            if travel >= s.max_travel:
                return Contact(pos, [], sample['load'], sample['current'], travel, 'travel-cap')
            if now > deadline:
                self._fail('timeout', 'sweep did not finish within its time budget')

    def back_off(self, contact, direction):
        """Stop pushing, retreat by the margin and confirm the effort has relaxed."""
        s = self.s
        self.servo.set_goal(contact.position)
        target = max(0, min(4095, contact.position - direction * s.backoff_margin))
        contact.limit = target
        self.servo.set_goal(target)
        deadline = self.clock() + s.settle_timeout
        sample = None
        while self.clock() < deadline:
            self.sleep(s.period)
            sample = self._read()
            self.on_sample(self.name, -direction, sample, dict(travel=0, lead=abs(target - sample['position']), goal=target))
            if abs(sample['position'] - target) <= s.settle_tolerance:
                break
        else:
            contact.backoff_complete = False
            # A joint that cannot retreat from its contact is bound or blocked; never carry on driving it.
            self._fail('backoff-incomplete', f'joint did not retreat to {target} within {s.settle_timeout:.0f} s; possible mechanical bind')
        if contact.bounded_by == 'contact' and sample and (abs(sample['load']) >= s.contact_load or sample['current'] >= s.contact_current):
            self._fail('load-persisted', 'effort stayed high after backing off; possible mechanical bind')
        return contact

    def run(self):
        s = self.s
        first = self._read()
        if first['torque']:
            raise ProbeAborted('torque-on', f'{self.name}: release torque before discovery')
        start = first['position']
        try:
            self.servo.configure(s.speed, s.torque_limit)
            self.servo.enable(start)
            self.armed_torque = True
            if abs(self._read()['position'] - start) > 16:
                self._fail('moved-on-enable', 'joint moved when torque was enabled; support the arm and retry')
            lower = self.back_off(self.sweep(-1), -1)
            self.servo.set_goal(start)
            self._settle(start)
            upper = self.back_off(self.sweep(1), 1)
            if upper.limit - lower.limit < s.min_span and not (lower.bounded_by == upper.bounded_by == 'encoder-end'):
                self._fail('range-too-small', f'discovered span {upper.limit - lower.limit} ticks is below {s.min_span}')
            home = start if lower.bounded_by == upper.bounded_by == 'encoder-end' else round((lower.limit + upper.limit) / 2)
            self.servo.set_goal(home)
            self._settle(home)
            return JointResult(self.name, start, lower, upper)
        finally:
            self.emergency_release()

    def _settle(self, target):
        # The servo's own speed register paces the move, so budget time from the remaining distance.
        deadline = self.clock() + self.s.settle_timeout + abs(self._read()['position'] - target) / (self.s.speed * .5)
        while self.clock() < deadline:
            self.sleep(self.s.period)
            sample = self._read()
            self.on_sample(self.name, 0, sample, dict(travel=0, lead=abs(target - sample['position']), goal=target))
            if abs(sample['position'] - target) <= self.s.settle_tolerance:
                return


# ---------------------------------------------------------------- controller

class DiscoveryController:
    """Explicit-arming run controller with progress/safety readouts (thread-safe snapshot)."""
    ARM_TTL = 60.

    def __init__(self, servos, settings=None, *, clock=time.monotonic, sleep=time.sleep, role='follower',
                 device_id='unknown', homings=None):
        self.servos, self.settings = servos, settings or ProbeSettings()
        self.clock, self.sleep = clock, sleep
        self.role, self.device_id = role, device_id
        self.homings = homings or {i: 0 for i in range(1, 7)}
        self.abort = threading.Event()
        self._lock = threading.Lock()
        self._state, self._error, self._code = 'idle', '', ''
        self._armed_at, self._joints = None, ()
        self.results = {}
        self._live = {}
        self._progress = {}
        self.stop_confirmed = None

    # -- state ------------------------------------------------------------
    def snapshot(self):
        with self._lock:
            return dict(state=self._state, error=self._error, code=self._code, joints=list(self._joints),
                        progress=dict(self._progress), live=dict(self._live), stop_confirmed=self.stop_confirmed,
                        results={n: self._summary(r) for n, r in self.results.items()},
                        limits=dict(speed=self.settings.speed, torque_limit=self.settings.torque_limit,
                                    abort_load=self.settings.abort_load, abort_current=self.settings.abort_current,
                                    max_travel=self.settings.max_travel, backoff_margin=self.settings.backoff_margin))

    @staticmethod
    def _summary(r):
        return dict(lower=r.lower.limit, upper=r.upper.limit, lower_reasons=r.lower.reasons, upper_reasons=r.upper.reasons,
                    lower_bound=r.lower.bounded_by, upper_bound=r.upper.bounded_by)

    def _set(self, state, error='', code=''):
        with self._lock:
            self._state, self._error, self._code = state, error, code

    def arm(self, joints=JOINT_NAMES, *, acknowledge=''):
        """Explicit operator arming. Required before any motor is commanded; expires."""
        if acknowledge != ARM_PHRASE:
            raise ValueError(f'Type {ARM_PHRASE} to confirm the arm is supported, clear, and power can be cut')
        joints = tuple(joints)
        if not joints or any(j not in JOINT_NAMES or j not in self.servos for j in joints) or len(set(joints)) != len(joints):
            raise ValueError('Select valid, distinct joints to probe')
        if self.snapshot()['state'] == 'running':
            raise ValueError('Discovery is already running')
        self.abort.clear()
        self.results = {}
        with self._lock:
            self._armed_at, self._joints = self.clock(), joints
            self._progress = {n: 0 for n in joints}
            self._live = {}
        self._set('armed')

    def disarm(self):
        with self._lock:
            self._armed_at = None
        if self.snapshot()['state'] == 'armed':
            self._set('idle')

    def emergency_stop(self):
        """Callable from any thread/UI: aborts the run and releases torque on every probed motor."""
        self.abort.set()
        ok = True
        for servo in self.servos.values():
            try:
                servo.release()
            except Exception:
                ok = False
        self.stop_confirmed = ok
        return ok

    def _on_sample(self, name, direction, sample, info):
        with self._lock:
            self._live = dict(joint=name, direction=direction, position=sample['position'], velocity=sample['velocity'],
                              load=sample['load'], current=sample['current'], temperature=sample['temperature'],
                              torque=sample['torque'], **info)

    def run(self):
        with self._lock:
            armed_at, joints = self._armed_at, self._joints
        if self.snapshot()['state'] != 'armed' or armed_at is None:
            raise ValueError('Arm discovery explicitly before starting')
        if self.clock() - armed_at > self.ARM_TTL:
            self._set('idle')
            raise ValueError('Arming expired; arm again')
        with self._lock:
            self._armed_at = None  # single use
        self._set('running')
        try:
            for index, name in enumerate(joints):
                probe = LimitProbe(name, self.servos[name], self.settings, clock=self.clock, sleep=self.sleep,
                                   abort=self.abort, on_sample=self._on_sample)
                result = probe.run()
                self.results[name] = result
                with self._lock:
                    self._progress[name] = 100
            self._set('done')
        except ProbeAborted as exc:
            self.stop_confirmed = self.emergency_stop()
            self._set('aborted', str(exc), exc.code)
        except Exception as exc:
            self.stop_confirmed = self.emergency_stop()
            self._set('failed', str(exc), 'unexpected')
        return self.snapshot()

    def run_async(self):
        thread = threading.Thread(target=self.run, name='LimitDiscovery', daemon=True)
        thread.start()
        return thread

    def result(self):
        if self.snapshot()['state'] != 'done':
            raise ValueError('Discovery has not completed successfully')
        return dict(self.results)


# ---------------------------------------------------------------- persistence

def build_calibration(results, homings, base=None):
    """Full LeRobot-format Calibration from discovered ranges (+ carried-over joints from `base`).

    Homing offsets are taken as given (the motor's existing registers); discovery
    never changes the coordinate frame. Returns (Calibration, carried_over names).
    """
    values, carried = {}, []
    for i, name in enumerate(JOINT_NAMES, 1):
        if name in results:
            # Like the guided workflow, the continuous wrist roll is stored as the full encoder turn.
            low, high = (0, 4095) if name == 'wrist_roll' else results[name].range
            values[name] = dict(id=i, drive_mode=0, homing_offset=int(homings[i]), range_min=int(low), range_max=int(high))
        elif base is not None:
            values[name] = dict(base.values[name])
            carried.append(name)
        else:
            raise ValueError(f'{name} was not probed; probe all six joints or supply the existing calibration to carry over')
    return Calibration(values), carried


@dataclass
class CalibrationEntry:
    run: Path
    method: str
    role: str
    device_id: str
    calibration_id: str
    created_at: float
    active: bool = False
    legacy: bool = False
    summary: str = ''


class CalibrationStore:
    """Per-run calibration directories (`<root>/<run>/calibration.json`, the wizard's layout).

    `setup.json` is the completion/selection record `load_saved_setup` honours
    (most recent wins). Auto-discovered runs are written WITHOUT it, so they can
    never silently shadow a manual calibration; `activate()` is the explicit,
    logged, reversible selection step.
    """

    def __init__(self, root, now=time.time):
        self.root, self.now = Path(root), now

    # -- writing ----------------------------------------------------------
    def _run_dir(self, prefix):
        self.root.mkdir(parents=True, exist_ok=True)
        stamp = int(self.now() * 1000)
        for n in range(1000):
            path = self.root / f'{prefix}-{stamp}{"" if n == 0 else "-" + str(n)}'
            try:
                path.mkdir()
                return path
            except FileExistsError:
                continue
        raise OSError('Cannot allocate a calibration run directory')

    def save_auto(self, results, *, role, device_id, homings, settings=None, base=None, backup=None):
        """Persist a discovered calibration as a new inactive run; returns its directory."""
        calibration, carried = build_calibration(results, homings, base)
        run = self._run_dir('auto')
        save_json(run / 'calibration.json', calibration.values)
        capture = RangeCapture(role, {i: int(homings[i]) for i in homings})
        capture.confirmed = set(JOINT_NAMES)
        for name in JOINT_NAMES:
            capture.ranges[name] = list(results[name].range if name in results else
                                        (calibration.values[name][k] for k in ('range_min', 'range_max')))
        binding_status = 'ok'
        try:
            save_binding(run / 'binding.json', capture.binding(device_id))
        except Exception as exc:  # discovery cannot know the reference pose; never fabricate a binding
            binding_status = 'unavailable: ' + str(exc)
        save_json(run / 'discovery.json', dict(schema=1, joints={n: dict(
            start=r.start, lower=asdict(r.lower), upper=asdict(r.upper)) for n, r in results.items()}))
        if backup is not None:
            save_json(run / 'previous-calibration.json', backup.values)
        self._provenance(run, AUTO, role, device_id, calibration, settings=asdict(settings) if settings else None,
                         carried_over=carried, binding_status=binding_status,
                         joints={n: dict(lower=r.lower.limit, upper=r.upper.limit,
                                         lower_evidence=r.lower.reasons or [r.lower.bounded_by],
                                         upper_evidence=r.upper.reasons or [r.upper.bounded_by]) for n, r in results.items()})
        return run

    def record_manual(self, run, calibration, role, device_id):
        """Provenance for a wizard-produced run (called by the guided workflow)."""
        self._provenance(Path(run), MANUAL, role, device_id, calibration)

    def _provenance(self, run, method, role, device_id, calibration, **extra):
        save_json(run / 'provenance.json', dict(schema=1, method=method, role=role, device_id=device_id,
                                                calibration_id=calibration.identity, created_at=self.now(),
                                                tool='lertx-limit-discovery' if method == AUTO else 'lertx-setup-wizard', **extra))

    # -- reading ----------------------------------------------------------
    def entries(self, role=None, device_id=None):
        found = []
        for cal in sorted(self.root.glob('*/calibration.json')) if self.root.exists() else []:
            run = cal.parent
            try:
                calibration = Calibration.load(cal)
                prov = self._json(run / 'provenance.json')
                setup = self._json(run / 'setup.json')
            except (OSError, ValueError):
                continue
            legacy = prov is None
            if prov is not None and prov.get('calibration_id') != calibration.identity:
                continue  # tampered or mismatched provenance is not offered
            meta = prov or setup or {}
            if (role and meta.get('role') != role) or (device_id and meta.get('device_id') != device_id):
                continue
            mtime = (run / 'setup.json').stat().st_mtime if (run / 'setup.json').exists() else cal.stat().st_mtime
            found.append(CalibrationEntry(run, (prov or {}).get('method', MANUAL), meta.get('role', ''), meta.get('device_id', ''),
                                          calibration.identity, (prov or {}).get('created_at', mtime), legacy=legacy,
                                          summary=self._summary(prov)))
        active = self.active(role, device_id)
        for entry in found:
            entry.active = bool(active and entry.run == active.run)
        return sorted(found, key=lambda e: e.created_at)

    @staticmethod
    def _summary(prov):
        if not prov:
            return 'manual (no provenance record)'
        if prov['method'] == AUTO:
            return 'auto-discovered from sensor feedback' + (f" · carried over {', '.join(prov['carried_over'])}" if prov.get('carried_over') else '')
        return 'manual guided calibration'

    @staticmethod
    def _json(path):
        if not path.exists():
            return None
        value = json.loads(path.read_text(encoding='utf-8'))
        if not isinstance(value, dict):
            raise ValueError('invalid record')
        return value

    def active(self, role=None, device_id=None):
        """The entry `load_saved_setup` would choose: newest setup.json for the role/device."""
        best = None
        for setup in self.root.glob('*/setup.json') if self.root.exists() else []:
            try:
                meta = self._json(setup)
            except (OSError, ValueError):
                continue
            if not meta or (role and meta.get('role') != role) or (device_id and meta.get('device_id') != device_id):
                continue
            if best is None or setup.stat().st_mtime > best[0]:
                best = (setup.stat().st_mtime, setup.parent, meta)
        if best is None:
            return None
        prov = None
        try:
            prov = self._json(best[1] / 'provenance.json')
        except (OSError, ValueError):
            pass
        return CalibrationEntry(best[1], (prov or {}).get('method', MANUAL), best[2].get('role', ''), best[2].get('device_id', ''),
                                best[2].get('calibration_id', ''), best[0], True, prov is None)

    # -- selection ----------------------------------------------------------
    def activate(self, run):
        """Explicitly select `run` as the saved calibration; logged so it can be rolled back."""
        run = Path(run)
        calibration = Calibration.load(run / 'calibration.json')
        prov = self._json(run / 'provenance.json')
        setup = self._json(run / 'setup.json')
        meta = prov or setup
        if not meta:
            raise ValueError('Run has no provenance or setup record')
        if prov and prov['calibration_id'] != calibration.identity:
            raise ValueError('Provenance does not match this calibration')
        if not (run / 'binding.json').exists():
            raise ValueError('This run has no joint binding, so it cannot be used for control; repeat discovery from the reference pose or calibrate manually')
        role, device_id = meta['role'], meta['device_id']
        previous = self.active(role, device_id)
        if previous and previous.run == run:
            return run
        if setup is None:
            save_json(run / 'setup.json', dict(schema=1, role=role, device_id=device_id, calibration_id=calibration.identity,
                                               method=(prov or {}).get('method', MANUAL)))
        latest = max([p.stat().st_mtime for p in self.root.glob('*/setup.json')] + [self.now()])
        stamp = latest + 1
        os.utime(run / 'setup.json', (stamp, stamp))
        self._log(dict(at=self.now(), run=run.name, role=role, device_id=device_id,
                       previous=previous.run.name if previous else None, method=(prov or {}).get('method', MANUAL)))
        return run

    def _log(self, item):
        path = self.root / 'activation-log.json'
        try:
            log = json.loads(path.read_text(encoding='utf-8'))['events']
        except (OSError, ValueError, KeyError):
            log = []
        save_json(path, dict(schema=1, events=log + [item]))

    def rollback(self, role, device_id):
        """Re-activate whatever was active before the most recent activation."""
        path = self.root / 'activation-log.json'
        try:
            events = [e for e in json.loads(path.read_text(encoding='utf-8'))['events']
                      if e['role'] == role and e['device_id'] == device_id]
        except (OSError, ValueError, KeyError):
            events = []
        current = self.active(role, device_id)
        for event in reversed(events):
            if current and event['run'] == current.run.name and event['previous']:
                target = self.root / event['previous']
                if not target.exists():
                    raise ValueError('The previously active calibration is missing')
                return self.activate(target)
        raise ValueError('No earlier calibration to roll back to')
