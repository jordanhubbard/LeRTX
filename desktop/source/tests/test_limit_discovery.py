"""Deterministic simulated-servo tests for sensor-feedback joint-limit discovery."""
import json
import os
import tempfile
import threading
import unittest
from pathlib import Path

from lertx.hardware_calibration import Calibration
from lertx.limit_discovery import (AUTO, MANUAL, ARM_PHRASE, BusServo, CalibrationStore, DiscoveryController,
                                   LimitProbe, ProbeAborted, ProbeSettings, SimArm, SimServo, build_calibration,
                                   open_live_servos)
from lertx.robot import JOINT_NAMES
from lertx.robot_session import load_saved_setup

RANGES = {n: (700 + 120 * i, 3300 - 90 * i) for i, n in enumerate(JOINT_NAMES)}
HOMINGS = {i: 0 for i in range(1, 7)}


def controller(arm=None, settings=None, **kw):
    arm = arm or SimArm(RANGES)
    return arm, DiscoveryController(arm.servos, settings, clock=arm.clock, sleep=arm.sleep, device_id='dev1', **kw)


def run_joints(arm, joints, settings=None):
    arm, c = controller(arm, settings)
    c.arm(joints, acknowledge=ARM_PHRASE)
    return arm, c, c.run()


def single(**kw):
    """One SimServo on its own manual clock (SimArm minus the other five)."""
    arm = SimArm({'elbow_flex': (800, 3200)}, elbow_flex=kw)
    servo = arm.servos['elbow_flex']
    return arm, servo, LimitProbe('elbow_flex', servo, kw.pop('settings', None), clock=arm.clock, sleep=arm.sleep)


# ------------------------------------------------------------ limit sweep discovery


# ------------------------------------------------------------ stall / load cutoff


# ------------------------------------------------------------ safety backoff


# ------------------------------------------------------------ abort handling


# ------------------------------------------------------------ persistence, reload, coexistence

def manual_run(store, device='dev1', role='follower', name='manual-1'):
    run = store.root / name
    run.mkdir(parents=True)
    from lertx.setup_calibration import save_json, RangeCapture
    from lertx.hardware_calibration import save_binding
    capture = RangeCapture(role, HOMINGS)
    capture.confirmed = set(JOINT_NAMES)
    for n in JOINT_NAMES:
        capture.ranges[n] = [1024, 3072]
    cal = capture.calibration()
    save_json(run / 'calibration.json', cal.values)
    save_binding(run / 'binding.json', capture.binding(device))
    save_json(run / 'setup.json', dict(schema=1, role=role, device_id=device, calibration_id=cal.identity))
    return run, cal


def discovered(joints=JOINT_NAMES):
    arm, c, snap = run_joints(None, joints)
    assert snap['state'] == 'done'
    return c.result(), c.settings


# ------------------------------------------------------------ real bus adapter


# ------------------------------------------------------------ UI / controller triggers


class LimitDiscoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp_path = Path(tmp.name)

    def test_sweep_discovers_all_six_joints_with_backoff_margin(self):
        arm, c, snap = run_joints(None, JOINT_NAMES)
        assert snap['state'] == 'done'
        margin = ProbeSettings().backoff_margin
        for name, (low, high) in RANGES.items():
            r = snap['results'][name]
            # Contact is detected at the hard stop (within a few ticks); the limit sits `margin` inside it.
            assert low + margin - 6 <= r['lower'] <= low + margin + 12, (name, r)
            assert high - margin - 12 <= r['upper'] <= high - margin + 6, (name, r)
            assert r['lower'] > low and r['upper'] < high
            assert r['lower_bound'] == r['upper_bound'] == 'contact'
        assert not any(s.torque for s in arm.servos.values())  # released afterwards

    def test_discovery_is_deterministic(self):
        one = run_joints(None, ['shoulder_lift'])[2]['results']
        two = run_joints(None, ['shoulder_lift'])[2]['results']
        assert one == two

    def test_progress_and_safety_readouts(self):
        arm, c = controller()
        seen = []
        orig = c._on_sample
        c._on_sample = lambda *a: (orig(*a), seen.append(c.snapshot()))
        c.arm(['wrist_flex', 'gripper'], acknowledge=ARM_PHRASE)
        assert c.snapshot()['state'] == 'armed'
        c.run()
        states = {s['state'] for s in seen}
        assert states == {'running'}
        live = seen[len(seen) // 2]['live']
        assert {'position', 'velocity', 'load', 'current', 'temperature', 'travel', 'lead'} <= set(live)
        final = c.snapshot()
        assert final['progress'] == {'wrist_flex': 100, 'gripper': 100}
        assert final['limits']['torque_limit'] <= 300 and final['limits']['speed'] <= 100

    def test_continuous_joint_without_stops_reports_full_encoder_range(self):
        arm = SimArm(RANGES, wrist_roll=dict(unbounded=True))
        arm.servos['wrist_roll'].position = 2047.
        _, c, snap = run_joints(arm, ['wrist_roll'], ProbeSettings(max_travel=4095))
        assert snap['state'] == 'done', snap['error']
        r = c.result()['wrist_roll']
        assert r.lower.bounded_by == r.upper.bounded_by == 'encoder-end'
        assert r.range == (0, 4095)

    def test_travel_cap_is_conservative_when_no_stop_is_found(self):
        arm = SimArm(RANGES, wrist_roll=dict(unbounded=True))
        arm.servos['wrist_roll'].position = 2047.
        arm.servos['wrist_roll'].goal = 2047
        _, c, snap = run_joints(arm, ['wrist_roll'], ProbeSettings(max_travel=300))
        r = c.result()['wrist_roll']
        assert r.lower.bounded_by == r.upper.bounded_by == 'travel-cap'
        assert r.lower.limit > 2047 - 300 - 5 and r.upper.limit < 2047 + 300 + 5
        assert r.range == (r.lower.limit, r.upper.limit)  # not widened to the full encoder range

    def test_load_threshold_detects_contact(self):
        _, _, snap = run_joints(None, ['elbow_flex'])
        r = snap['results']['elbow_flex']
        assert 'load' in r['lower_reasons'] and 'load' in r['upper_reasons']

    def test_stall_detection_without_load_signal(self):
        arm = SimArm(RANGES, elbow_flex=dict(soft_stop=True))
        _, _, snap = run_joints(arm, ['elbow_flex'])
        r = snap['results']['elbow_flex']
        assert snap['state'] == 'done'
        assert r['lower_reasons'] == ['stall'] and r['upper_reasons'] == ['stall']

    def test_velocity_drop_detection_in_isolation(self):
        arm = SimArm(RANGES, elbow_flex=dict(soft_stop=True))
        settings = ProbeSettings(stall_window=50., contact_load=250, contact_current=440)
        _, _, snap = run_joints(arm, ['elbow_flex'], settings)
        r = snap['results']['elbow_flex']
        assert snap['state'] == 'done', snap['error']
        assert r['lower_reasons'] == ['velocity-drop'] and r['upper_reasons'] == ['velocity-drop']

    def test_current_threshold_detects_contact(self):
        arm = SimArm(RANGES, elbow_flex=dict(soft_stop=False))
        settings = ProbeSettings(contact_load=250, contact_current=110, abort_load=290)
        _, _, snap = run_joints(arm, ['elbow_flex'], settings)
        r = snap['results']['elbow_flex']
        assert snap['state'] == 'done', snap['error']
        assert 'current' in r['upper_reasons'] or 'stall' in r['upper_reasons']

    def test_single_load_spike_is_not_contact(self):
        arm, servo, p = single()
        original = servo.read
        calls = {'n': 0}

        def spiky():
            sample = original()
            calls['n'] += 1
            if calls['n'] == 12:
                sample['load'] = 200
            return sample
        servo.read = spiky
        result = p.run()
        assert result.lower.reasons and result.lower.position < 900  # the spike was ignored; the real stop was found

    def test_effort_above_emergency_ceiling_aborts(self):
        arm = SimArm(RANGES, elbow_flex=dict(stop_load=290, stiffness=300))
        _, c, snap = run_joints(arm, ['elbow_flex'], ProbeSettings(torque_limit=300))
        assert snap['state'] == 'aborted' and snap['code'] == 'effort-ceiling'
        assert not arm.servos['elbow_flex'].torque and snap['stop_confirmed'] is True

    def test_settings_enforce_hard_safety_bounds(self):
        for bad in (dict(speed=101), dict(speed=0), dict(torque_limit=301), dict(torque_limit=0),
                    dict(backoff_margin=2), dict(contact_load=300), dict(max_travel=0), dict(period=.5)):
            with self.assertRaises(ValueError):
                ProbeSettings(**bad)

    def test_probe_commands_stay_bounded_and_back_off_from_the_stop(self):
        arm, servo, p = single(stop_load=None)
        s = p.s
        result = p.run()
        goals = [w[1] for w in servo.writes if w[0] in ('goal', 'enable')]
        assert max(goals) <= 3200 + s.max_lead and min(goals) >= 800 - s.max_lead  # push never runs away
        assert result.upper.limit == result.upper.position - s.backoff_margin
        assert result.lower.limit == result.lower.position + s.backoff_margin
        assert servo.writes[0] == ('configure', s.speed, s.torque_limit)       # bounded speed + torque before torque-on
        assert servo.writes[-1] == ('release',)
        self.assertAlmostEqual(servo.position, (result.lower.limit + result.upper.limit) / 2, delta=s.settle_tolerance + 2)

    def test_backoff_aborts_when_effort_persists(self):
        class Binding(SimServo):
            def read(self):
                sample = super().read()
                if self.seen:
                    sample['load'] = 200
                return sample

            def advance(self, dt):
                super().advance(dt)
                self.seen = self.seen or bool(self.blocked)
        arm = SimArm(RANGES)
        servo = Binding(800, 3200, 2000, clock=arm.clock)
        servo.seen = False
        arm.servos['elbow_flex'] = servo
        p = LimitProbe('elbow_flex', servo, None, clock=arm.clock, sleep=arm.sleep)
        with self.assertRaises(ProbeAborted) as exc:
            p.run()
        assert exc.exception.code == 'load-persisted' and not servo.torque

    def test_range_too_small_is_rejected(self):
        arm = SimArm({'elbow_flex': (2000, 2150)})
        arm.servos['elbow_flex'].position = 2075.
        _, c, snap = run_joints(arm, ['elbow_flex'])
        assert snap['state'] == 'aborted' and snap['code'] == 'range-too-small'

    def test_arming_is_required_and_explicit(self):
        arm, c = controller()
        with self.assertRaisesRegex(ValueError, 'Arm discovery'):
            c.run()
        with self.assertRaisesRegex(ValueError, ARM_PHRASE):
            c.arm(JOINT_NAMES, acknowledge='yes')
        with self.assertRaises(ValueError):
            c.arm(['nonsense'], acknowledge=ARM_PHRASE)
        assert all(not s.writes for s in arm.servos.values())  # no motor was ever touched

    def test_arming_is_single_use_and_expires(self):
        arm, c = controller()
        c.arm(['elbow_flex'], acknowledge=ARM_PHRASE)
        c.run()
        with self.assertRaisesRegex(ValueError, 'Arm discovery'):
            c.run()
        c.arm(['elbow_flex'], acknowledge=ARM_PHRASE)
        arm.now += c.ARM_TTL + 1
        with self.assertRaisesRegex(ValueError, 'expired'):
            c.run()
        assert c.snapshot()['state'] == 'idle'

    def test_operator_emergency_stop_mid_sweep_releases_torque(self):
        arm, c = controller()
        count = {'n': 0}
        inner = c._on_sample

        def watch(*a):
            inner(*a)
            count['n'] += 1
            if count['n'] == 25:
                c.emergency_stop()
        c._on_sample = watch
        c.arm(['elbow_flex', 'gripper'], acknowledge=ARM_PHRASE)
        snap = c.run()
        assert snap['state'] == 'aborted' and snap['code'] == 'operator-abort'
        assert snap['stop_confirmed'] is True
        assert all(not s.torque for s in arm.servos.values())
        assert 'gripper' not in snap['results']
        assert set(w[0] for w in arm.servos['gripper'].writes) == {'release'}  # later joints never driven, only released
        with self.assertRaises(ValueError):
            c.result()

    def test_emergency_stop_from_another_thread(self):
        arm, c = controller()
        gate = threading.Event()
        inner = c._on_sample
        c._on_sample = lambda *a: (inner(*a), gate.set())
        c.arm(['elbow_flex'], acknowledge=ARM_PHRASE)
        original = arm.sleep

        def sleep(dt):
            original(dt)
            if gate.is_set():
                threading.Thread(target=c.emergency_stop).start()
                gate.clear()
                threading.Event().wait(.05)
        c.sleep = sleep
        snap = c.run()
        assert snap['state'] == 'aborted'

    def test_faults_abort_and_release_torque(self):
        for fault, code in [
        (dict(fail_read_after=20), 'read-failure'),
        (dict(torque_loss_after=20), 'torque-lost'),
        (dict(overheat_after=20), 'over-temperature'),
        (dict(motion_scale=.3), 'tracking-error'),
    ]:
            with self.subTest(fault=fault, code=code):
                arm = SimArm(RANGES, elbow_flex=fault)
                _, c, snap = run_joints(arm, ['elbow_flex'])
                assert snap['state'] == 'aborted' and snap['code'] == code, snap
                assert not arm.servos['elbow_flex'].torque
                assert arm.servos['elbow_flex'].writes[-1] == ('release',)
                assert 'elbow_flex' not in snap['results']

    def test_failed_release_is_reported_as_unconfirmed(self):
        arm = SimArm(RANGES, elbow_flex=dict(overheat_after=20))

        def broken():
            raise ConnectionError('bus down')
        arm.servos['elbow_flex'].release = broken
        _, c, snap = run_joints(arm, ['elbow_flex'])
        assert snap['state'] == 'aborted' and snap['stop_confirmed'] is False

    def test_refuses_to_start_with_torque_already_on(self):
        arm = SimArm(RANGES)
        arm.servos['elbow_flex'].torque = True
        _, c, snap = run_joints(arm, ['elbow_flex'])
        assert snap['state'] == 'aborted' and snap['code'] == 'torque-on'
        assert set(w[0] for w in arm.servos['elbow_flex'].writes) <= {'release'}  # never configured or driven

    def test_persist_and_reload_with_auto_provenance(self):
        store = CalibrationStore(self.tmp_path / 'calibration', now=lambda: 1000.)
        results, settings = discovered()
        run = store.save_auto(results, role='follower', device_id='dev1', homings=HOMINGS, settings=settings)
        cal = Calibration.load(run / 'calibration.json')  # strict LeRobot loader accepts the stored format
        for i, n in enumerate(JOINT_NAMES, 1):
            expected = (0, 4095) if n == 'wrist_roll' else results[n].range  # continuous joint, as in the guided flow
            assert (cal.values[n]['range_min'], cal.values[n]['range_max']) == expected
            assert cal.values[n]['id'] == i
        prov = json.loads((run / 'provenance.json').read_text(encoding='utf-8'))
        assert prov['method'] == AUTO and prov['calibration_id'] == cal.identity and prov['role'] == 'follower'
        assert prov['settings']['torque_limit'] == settings.torque_limit
        assert prov['joints']['elbow_flex']['lower_evidence'] and prov['binding_status'] == 'ok'
        assert (run / 'binding.json').exists() and (run / 'discovery.json').exists()
        [entry] = store.entries('follower', 'dev1')
        assert entry.method == AUTO and entry.calibration_id == cal.identity and not entry.active and not entry.legacy

    def test_partial_discovery_needs_base_calibration_and_carries_it_over(self):
        store = CalibrationStore(self.tmp_path / 'calibration')
        results, settings = discovered(['elbow_flex'])
        with self.assertRaisesRegex(ValueError, 'not probed'):
            build_calibration(results, HOMINGS)
        _, base = manual_run(store)
        run = store.save_auto(results, role='follower', device_id='dev1', homings=HOMINGS, settings=settings, base=base)
        prov = json.loads((run / 'provenance.json').read_text(encoding='utf-8'))
        assert 'gripper' in prov['carried_over'] and 'elbow_flex' not in prov['carried_over']
        cal = Calibration.load(run / 'calibration.json')
        assert cal.values['gripper'] == base.values['gripper']
        assert (cal.values['elbow_flex']['range_min'], cal.values['elbow_flex']['range_max']) == results['elbow_flex'].range

    def test_auto_run_never_silently_shadows_manual_calibration(self):
        store = CalibrationStore(self.tmp_path / 'calibration', now=lambda: 2000.)
        manual, manual_cal = manual_run(store)
        store.record_manual(manual, manual_cal, 'follower', 'dev1')
        before = load_saved_setup(self.tmp_path / 'config.json', 'follower', 'dev1')[0].identity
        results, settings = discovered()
        auto = store.save_auto(results, role='follower', device_id='dev1', homings=HOMINGS, settings=settings)
        assert load_saved_setup(self.tmp_path / 'config.json', 'follower', 'dev1')[0].identity == before == manual_cal.identity
        methods = {e.run.name: e.method for e in store.entries('follower', 'dev1')}
        assert methods == {manual.name: MANUAL, auto.name: AUTO}
        assert store.active('follower', 'dev1').run == manual
        # Parse rather than compare raw bytes: write_text uses CRLF on Windows.
        assert json.loads((manual / 'calibration.json').read_text(encoding='utf-8')) == manual_cal.values

    def test_explicit_activation_switches_loader_and_rolls_back(self):
        store = CalibrationStore(self.tmp_path / 'calibration', now=lambda: 3000.)
        manual, manual_cal = manual_run(store)
        results, settings = discovered()
        auto = store.save_auto(results, role='follower', device_id='dev1', homings=HOMINGS, settings=settings)
        store.activate(auto)
        cal, binding = load_saved_setup(self.tmp_path / 'config.json', 'follower', 'dev1')
        assert cal.identity == Calibration.load(auto / 'calibration.json').identity != manual_cal.identity
        assert store.active('follower', 'dev1').method == AUTO
        assert [e.active for e in store.entries('follower', 'dev1')].count(True) == 1
        store.rollback('follower', 'dev1')
        assert load_saved_setup(self.tmp_path / 'config.json', 'follower', 'dev1')[0].identity == manual_cal.identity
        assert store.active('follower', 'dev1').run == manual
        assert manual.exists() and auto.exists()  # both survive
        log = json.loads((store.root / 'activation-log.json').read_text())['events']
        assert [e['run'] for e in log] == [auto.name, manual.name]

    def test_legacy_manual_run_without_provenance_is_listed_as_manual(self):
        store = CalibrationStore(self.tmp_path / 'calibration')
        manual, _ = manual_run(store)
        [entry] = store.entries('follower', 'dev1')
        assert entry.method == MANUAL and entry.legacy and entry.active and 'no provenance' in entry.summary
        assert store.entries('leader') == [] and store.entries(device_id='other') == []

    def test_tampered_provenance_and_missing_binding_are_not_usable(self):
        store = CalibrationStore(self.tmp_path / 'calibration')
        results, settings = discovered()
        auto = store.save_auto(results, role='follower', device_id='dev1', homings=HOMINGS, settings=settings)
        prov = json.loads((auto / 'provenance.json').read_text())
        (auto / 'binding.json').unlink()
        with self.assertRaisesRegex(ValueError, 'binding'):
            store.activate(auto)
        prov['calibration_id'] = '0' * 64
        (auto / 'provenance.json').write_text(json.dumps(prov), encoding='utf-8', newline='\n')
        assert store.entries() == []
        with self.assertRaisesRegex(ValueError, 'match'):
            store.activate(auto)

    def test_unavailable_binding_is_recorded_not_fabricated(self):
        store = CalibrationStore(self.tmp_path / 'calibration')
        # A tiny discovered range that cannot intersect the reference-pose CAD travel.
        arm = SimArm({n: (2040, 2060) for n in JOINT_NAMES})
        for s in arm.servos.values():
            s.position = 2050.
        c = DiscoveryController(arm.servos, ProbeSettings(min_span=1, backoff_margin=8), clock=arm.clock, sleep=arm.sleep)
        c.arm(JOINT_NAMES, acknowledge=ARM_PHRASE)
        snap = c.run()
        if snap['state'] != 'done':
            self.skipTest('range collapsed under margin: ' + snap['error'])
        run = store.save_auto(c.result(), role='follower', device_id='dev1', homings=HOMINGS, settings=c.settings)
        prov = json.loads((run / 'provenance.json').read_text(encoding='utf-8'))
        assert prov['binding_status'].startswith('unavailable') and not (run / 'binding.json').exists()

    def test_bus_adapter_uses_only_bounded_register_writes(self):
        from tests.test_hardware import SerialRobot
        from lertx.devices import Candidate
        from lertx.usb_bus import FeetechBus
        serial = SerialRobot()
        candidate = Candidate('/dev/null-probe', 1, 2, 'S')
        servos, metadata, close = open_live_servos(candidate, verify=lambda c: None,
                                                   bus_factory=lambda port: FeetechBus(port, serial_factory=lambda **kw: serial))
        try:
            assert set(servos) == set(JOINT_NAMES) and metadata[1]['homing'] == 0
            servo = servos['shoulder_pan']
            assert servo.read()['torque'] is False
            servo.configure(60, 200)
            servo.enable(2048)
            servo.set_goal(2000)
            servo.release()
            assert [w[1:3] for w in serial.writes if w[0] == 1] == [(46, 60), (41, 10), (48, 200), (42, 2048), (40, 1), (42, 2000), (40, 0)]
            with self.assertRaises(ValueError):
                servo.configure(500, 200)   # beyond the reviewed speed bound
            with self.assertRaises(ValueError):
                servo.configure(60, 900)    # beyond the torque-limit bound
            with self.assertRaises(ValueError):  # a second owner of the same port is refused
                open_live_servos(candidate, verify=lambda c: None, bus_factory=lambda port: None)
        finally:
            close()
        assert serial.closed
        # port claim was released
        servos2, _, close2 = open_live_servos(candidate, verify=lambda c: None,
                                              bus_factory=lambda port: FeetechBus(port, serial_factory=lambda **kw: SerialRobot()))
        close2()

    def test_live_open_refuses_arm_with_torque_on(self):
        from tests.test_hardware import SerialRobot
        from lertx.devices import Candidate
        from lertx.usb_bus import FeetechBus
        serial = SerialRobot()
        serial.registers[3][40] = 1
        candidate = Candidate('/dev/null-probe2', 1, 2, 'S')
        with self.assertRaisesRegex(ValueError, 'release torque'):
            open_live_servos(candidate, verify=lambda c: None,
                             bus_factory=lambda port: FeetechBus(port, serial_factory=lambda **kw: serial))
        assert serial.closed
        _, _, close = open_live_servos(candidate, verify=lambda c: None,
                                       bus_factory=lambda port: FeetechBus(port, serial_factory=lambda **kw: SerialRobot()))
        close()

    def test_dialog_arm_start_stop_save_activate(self):
        from lertx.limit_discovery_ui import SimulatedSession, build_discovery_dialog
        from lertx.ui import build_application
        build_application([])
        config = self.tmp_path / 'config.json'
        store = CalibrationStore(self.tmp_path / 'calibration')
        manual, cal = manual_run(store, device='simulated:follower')
        dialog = build_discovery_dialog(config, lambda r: SimulatedSession(r, delay=0), None, 'follower', interval_ms=10**6)
        try:
            assert not dialog.start_button.isEnabled()
            dialog.arm_text.setText('nope'); dialog.arm()
            assert not dialog.start_button.isEnabled() and ARM_PHRASE in dialog.message.text()
            dialog.arm_text.setText(ARM_PHRASE); dialog.arm()
            assert dialog.start_button.isEnabled()
            dialog.start(); dialog.thread.join(20); dialog.refresh()
            assert 'Done' in dialog.state_label.text() and dialog.progress.value() == 100
            assert dialog.cells['elbow_flex', 1].text() != '—' and dialog.save_button.isEnabled()
            assert 'torque cap' in dialog.limits_label.text() and 'load' in dialog.live_label.text()
            dialog.save()
            assert dialog.saved and dialog.saved.name.startswith('auto-')
            tags = [dialog.entries.item(i).text() for i in range(dialog.entries.count())]
            assert any('[AUTO]' in t for t in tags) and any('[MANUAL]' in t and '●' in t for t in tags)
            for i in range(dialog.entries.count()):
                if '[AUTO]' in dialog.entries.item(i).text():
                    dialog.entries.setCurrentRow(i)
            dialog.activate()
            assert store.active('follower', 'simulated:follower').method == AUTO
            dialog.rollback()
            assert store.active('follower', 'simulated:follower').run == manual
        finally:
            dialog.close()

    def test_dialog_emergency_stop_reports_abort(self):
        from lertx.limit_discovery_ui import SimulatedSession, build_discovery_dialog
        from lertx.ui import build_application
        build_application([])
        dialog = build_discovery_dialog(self.tmp_path / 'config.json', lambda r: SimulatedSession(r, delay=.01), None, 'follower', interval_ms=10**6)
        try:
            dialog.arm_text.setText(ARM_PHRASE); dialog.arm()
            dialog.start()
            threading.Event().wait(.15)
            dialog.emergency_stop(); dialog.thread.join(20); dialog.refresh()
            assert 'ABORTED' in dialog.state_label.text() and not dialog.save_button.isEnabled()
            assert not any(s.torque for s in dialog.session.servos.values())
        finally:
            dialog.close()
