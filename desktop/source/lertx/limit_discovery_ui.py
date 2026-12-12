"""Calibration > Automatic joint-limit discovery panel (arming, progress, safety readouts, source selection)."""
import time
from pathlib import Path

from .limit_discovery import (ARM_PHRASE, AUTO, CalibrationStore, DiscoveryController, ProbeSettings, SimArm,
                              open_live_servos)
from .robot import JOINT_NAMES


class SimulatedSession:
    """Deterministic simulated arm; no hardware is touched. A tiny real sleep keeps progress visible."""
    simulated = True

    def __init__(self, role='follower', delay=.002):
        self.arm = SimArm({n: (700 + 120 * i, 3300 - 90 * i) for i, n in enumerate(JOINT_NAMES)})
        self.device_id = 'simulated:' + role
        self.homings = {i: 0 for i in range(1, 7)}
        self.clock = self.arm.clock
        self.delay = delay
        self.servos = self.arm.servos

    def sleep(self, dt):
        self.arm.sleep(dt)
        time.sleep(self.delay)

    def close(self):
        pass


class LiveSession:
    """Real SO-101 on the role's assigned USB port. Fails clearly if the port is busy or torque is on."""
    simulated = False

    def __init__(self, owner, role):
        from .devices import RoleAssignments, scan_candidates
        roles = RoleAssignments(Path(owner.config_path).parent / 'devices.json')
        state, candidate = roles.resolve(role, scan_candidates())
        if state != 'assigned':
            raise ValueError(f'No {role} arm is assigned and attached ({state}). Assign it in Devices first.')
        self.servos, metadata, self.close = open_live_servos(candidate)
        self.device_id = candidate.identity or 'session:' + candidate.port
        self.homings = {i: m['homing'] for i, m in metadata.items()}
        self.clock, self.sleep = time.monotonic, time.sleep


def build_discovery_dialog(config_path, session_factory, parent=None, role='follower', interval_ms=100):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import (QCheckBox, QDialog, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget,
                                   QProgressBar, QPushButton, QVBoxLayout)

    store = CalibrationStore(Path(config_path).parent / 'calibration')

    class DiscoveryDialog(QDialog):
        def __init__(self):
            super().__init__(parent)
            self.session = self.controller = self.thread = None
            self.saved = None
            self.setWindowTitle('Automatic joint-limit discovery')
            self.resize(640, 640)
            layout = QVBoxLayout(self)
            note = QLabel('Alternative to guided calibration: the arm probes each joint slowly under a bounded torque limit and '
                          'stops on sensor feedback (stall, velocity drop, load/current), backs off a safety margin and records '
                          'the limits. Motors MOVE. Support the arm, keep clear and keep the power switch within reach. '
                          'Nothing is written to motor EEPROM, and your manual calibration is never replaced unless you activate a new one.')
            note.setWordWrap(True)
            layout.addWidget(note)
            self.joint_checks = {}
            row = QHBoxLayout()
            for n in JOINT_NAMES:
                box = QCheckBox(n.replace('_', ' ')); box.setChecked(True); box.setAccessibleName('Probe ' + n.replace('_', ' '))
                row.addWidget(box); self.joint_checks[n] = box
            layout.addLayout(row)
            self.limits_label = QLabel(); self.limits_label.setAccessibleName('Safety limits'); layout.addWidget(self.limits_label)
            arm_row = QHBoxLayout()
            self.arm_text = QLineEdit(); self.arm_text.setPlaceholderText(f'Type {ARM_PHRASE} to arm')
            self.arm_text.setAccessibleName('Arm confirmation phrase'); self.arm_text.returnPressed.connect(self.arm); arm_row.addWidget(self.arm_text)
            self.arm_button = QPushButton('Arm'); self.arm_button.clicked.connect(self.arm); arm_row.addWidget(self.arm_button)
            self.start_button = QPushButton('Start discovery'); self.start_button.setEnabled(False)
            self.start_button.clicked.connect(self.start); arm_row.addWidget(self.start_button)
            self.stop_button = QPushButton('EMERGENCY STOP')
            self.stop_button.setStyleSheet('background:#c62828;color:white;font-weight:bold')
            self.stop_button.setAccessibleName('Emergency stop'); self.stop_button.setToolTip('Release torque immediately')
            self.stop_button.clicked.connect(self.emergency_stop); arm_row.addWidget(self.stop_button)
            layout.addLayout(arm_row)
            self.state_label = QLabel('Idle — not armed'); self.state_label.setAccessibleName('Discovery state'); layout.addWidget(self.state_label)
            self.progress = QProgressBar(); self.progress.setRange(0, 100); self.progress.setAccessibleName('Discovery progress'); layout.addWidget(self.progress)
            self.live_label = QLabel('Safety readout: —'); self.live_label.setAccessibleName('Safety readout'); layout.addWidget(self.live_label)
            grid = QGridLayout(); layout.addLayout(grid)
            for c, t in enumerate(('Joint', 'Lower', 'Upper', 'Evidence')):
                grid.addWidget(QLabel(t), 0, c)
            self.cells = {}
            for r, n in enumerate(JOINT_NAMES, 1):
                grid.addWidget(QLabel(n.replace('_', ' ').title()), r, 0)
                for c in (1, 2, 3):
                    label = QLabel('—'); grid.addWidget(label, r, c); self.cells[n, c] = label
            save_row = QHBoxLayout()
            self.save_button = QPushButton('Save as auto-discovered calibration'); self.save_button.setEnabled(False)
            self.save_button.clicked.connect(self.save); save_row.addWidget(self.save_button)
            self.activate_button = QPushButton('Use selected calibration'); self.activate_button.clicked.connect(self.activate)
            save_row.addWidget(self.activate_button)
            self.rollback_button = QPushButton('Roll back'); self.rollback_button.clicked.connect(self.rollback)
            save_row.addWidget(self.rollback_button)
            layout.addLayout(save_row)
            self.entries = QListWidget(); self.entries.setAccessibleName('Calibration sources'); layout.addWidget(self.entries, 1)
            self.message = QLabel(); self.message.setWordWrap(True); self.message.setAccessibleName('Discovery message')
            layout.addWidget(self.message)
            self.timer = QTimer(self); self.timer.timeout.connect(self.refresh); self.timer.start(interval_ms)
            self.finished.connect(self.shutdown)
            self.refresh_entries()
            self.refresh()

        # -- actions ------------------------------------------------------
        def notify(self, text, error=False):
            self.message.setText(text)
            self.message.setStyleSheet('color:#c62828;font-weight:bold' if error else '')

        def set_editable(self, editable):
            for box in self.joint_checks.values():
                box.setEnabled(editable)
            self.arm_text.setEnabled(editable); self.arm_button.setEnabled(editable)

        def _open(self):
            if self.session is None:
                self.session = session_factory(role)
                self.controller = DiscoveryController(self.session.servos, ProbeSettings(), clock=self.session.clock,
                                                      sleep=self.session.sleep, role=role, device_id=self.session.device_id,
                                                      homings=self.session.homings)

        def arm(self):
            try:
                self._open(); self.saved = None
                joints = [n for n, b in self.joint_checks.items() if b.isChecked()]
                if not joints:
                    raise ValueError('Select at least one joint to probe.')
                self.controller.arm(joints, acknowledge=self.arm_text.text().strip())
                self.arm_text.clear()
                self.start_button.setEnabled(True); self.notify('Armed (expires in 60 s). Press Start discovery.')
            except Exception as exc:
                self.start_button.setEnabled(False)
                self.notify(str(exc), True)

        def start(self):
            try:
                self.start_button.setEnabled(False); self.save_button.setEnabled(False)
                self.thread = self.controller.run_async(); self.notify('')
                self.set_editable(False)
            except Exception as exc:
                self.notify(str(exc), True)

        def emergency_stop(self):
            if self.controller:
                ok = self.controller.emergency_stop()
                self.notify('Emergency stop sent; torque released.' if ok else
                            'STOP UNCONFIRMED — cut motor power if the arm is still driven.', not ok)

        def save(self):
            try:
                results = self.controller.result()
                from .hardware_calibration import Calibration
                base = None
                if len(results) < 6:
                    active = store.active(role, self.session.device_id)
                    if not active:
                        raise ValueError('Probe all six joints, or calibrate once manually so untouched joints can be carried over.')
                    base = Calibration.load(active.run / 'calibration.json')
                self.saved = store.save_auto(results, role=role, device_id=self.session.device_id, homings=self.session.homings,
                                             settings=self.controller.settings, base=base)
                self.save_button.setEnabled(False)
                self.notify(f'Saved {self.saved.name} (not active). Select it below and choose “Use selected calibration” to switch.')
                self.refresh_entries()
            except Exception as exc:
                self.notify(str(exc), True)

        def selected_run(self):
            item = self.entries.currentItem()
            return Path(item.data(0x0100)) if item else None

        def activate(self):
            try:
                run = self.selected_run()
                if run is None:
                    raise ValueError('Select a calibration first')
                store.activate(run); self.notify('Activated ' + run.name + '. Reconnect the arm to use it.')
                self.refresh_entries()
            except Exception as exc:
                self.notify(str(exc), True)

        def rollback(self):
            try:
                run = store.rollback(role, self.session.device_id if self.session else self._device_hint())
                self.notify('Rolled back to ' + run.name); self.refresh_entries()
            except Exception as exc:
                self.notify(str(exc), True)

        def _device_hint(self):
            active = store.active(role)
            return active.device_id if active else ''

        def refresh_entries(self):
            from PySide6.QtWidgets import QListWidgetItem
            self.entries.clear()
            for e in reversed(store.entries(role)):
                tag = 'AUTO' if e.method == AUTO else 'MANUAL'
                item = QListWidgetItem(f"{'● ' if e.active else '  '}[{tag}] {e.run.name} — {e.summary}")
                item.setData(0x0100, str(e.run)); self.entries.addItem(item)

        # -- readouts -----------------------------------------------------
        def refresh(self):
            if not self.controller:
                d = ProbeSettings()
                self.limits_label.setText(f'Limits: speed {d.speed:.0f} ticks/s · torque cap {d.torque_limit}/1000 '
                                          f'({d.torque_limit / 10:.0f}%) · travel ≤ {d.max_travel} ticks · effort ceilings enforced')
                return
            s = self.controller.snapshot()
            lim = s['limits']
            self.limits_label.setText(f"Limits: speed {lim['speed']:.0f} ticks/s · torque cap {lim['torque_limit']}/1000 · abort at load "
                                      f"{lim['abort_load']} / current {lim['abort_current']} · travel ≤ {lim['max_travel']} ticks · backoff {lim['backoff_margin']}")
            label = {'idle': 'Idle — not armed', 'armed': 'ARMED — ready to start', 'running': 'RUNNING — motors are moving',
                     'done': 'Done — review limits, then save', 'aborted': 'ABORTED — torque released: ' + s['error'],
                     'failed': 'FAILED — torque released: ' + s['error']}[s['state']]
            self.state_label.setText(label)
            self.state_label.setStyleSheet('font-weight:bold;color:' + {'aborted': '#c62828', 'failed': '#c62828', 'running': '#ef6c00', 'done': '#2e7d32'}.get(s['state'], 'inherit'))
            if s['stop_confirmed'] is False:
                self.state_label.setText(self.state_label.text() + ' — STOP UNCONFIRMED, cut motor power')
            joints = s['joints'] or []
            self.progress.setValue(round(sum(s['progress'].get(n, 0) for n in joints) / len(joints)) if joints else 0)
            live = s['live']
            if live:
                self.live_label.setText(f"{live['joint']} · pos {live['position']} · vel {live['velocity']} · load {live['load']} · "
                                        f"current {live['current']} · {live['temperature']} °C · travel {live['travel']:.0f} · lead {live['lead']:.0f}")
            for n in JOINT_NAMES:
                r = s['results'].get(n)
                self.cells[n, 1].setText('—' if not r else str(r['lower']))
                self.cells[n, 2].setText('—' if not r else str(r['upper']))
                self.cells[n, 3].setText('—' if not r else f"{'/'.join(r['lower_reasons'] or [r['lower_bound']])} · {'/'.join(r['upper_reasons'] or [r['upper_bound']])}")
            self.save_button.setEnabled(s['state'] == 'done' and self.saved is None)
            if s['state'] in ('done', 'aborted', 'failed'):
                self.set_editable(True)
                self.start_button.setEnabled(False)

        def shutdown(self, *_):
            self.timer.stop()
            if self.controller:
                self.controller.emergency_stop()
            if self.thread:
                self.thread.join(2)
            if self.session:
                self.session.close()
                self.session = None

    return DiscoveryDialog()
