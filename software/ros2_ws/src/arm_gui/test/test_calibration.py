"""The calibration bench (no Qt) and the «Βαθμονόμηση» panel, with the arm.yaml of the repo."""

import math
import os

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
arm_config = pytest.importorskip("arm_calibration.arm_config")
from arm_gui.calibration import Bench, nest, zero_for  # noqa: E402
import test_gui_smoke as smoke  # noqa: E402

app = smoke.app          # the same fixtures (window with a fake ROS bridge) as the smoke tests
window = smoke.window


def params():
    """/arm_calibration as the bridge gives it: [{'name', 'value', ...}] of arm.yaml."""
    return [{"name": n, "value": v, "type": "other", "description": "", "read_only": False, "min": None,
             "max": None} for n, v in arm_config.parameters(arm_config.load()).items()]


@pytest.fixture
def bench():
    b = Bench()
    b.data = nest({p["name"]: p["value"] for p in params()})
    return b


SCAN = {"0": {"devices": ["PCA9685"], "encoder": None},
        "1": {"devices": ["AS5600"], "encoder": {"raw_deg": 112.7, "status": "OK"}},
        "2": {"devices": ["AS5600"], "encoder": {"raw_deg": 267.9, "status": "OK"}}}


def test_nest_gives_back_the_file(bench):
    data = arm_config.load()
    assert bench.data["joints"]["joint_1"] == data["joints"]["joint_1"]
    assert bench.data["encoders"]["enc_4"] == {"channel": None}          # -1 → null
    assert arm_config.validate(bench.data) == []


def routine_done(bench, request, result):
    return bench.handle({"id": request["id"], "op": "routine", "ok": True, "result": result})


def test_identify_runs_every_joint_of_the_group_then_says_what_it_found(bench):
    group = bench.groups()[0]
    assert group.joints == ("joint_1", "joint_2")
    first = bench.identify(group)
    assert first["name"] == "identify" and first["servos"] == {"servo_1": 1, "servo_2": -1}
    bench.handle({"id": first["id"], "op": "progress", "ok": True, "result": "0.5 s: κανάλι 2 +3.2°"})
    [second] = routine_done(bench, first, {"moved": {"1": 0.2, "2": 3.4}, "main": 2})
    assert second["servos"] == {"servo_1": 1, "servo_2": 1}
    assert routine_done(bench, second, {"moved": {"1": -3.1, "2": 0.3}, "main": 1}) == []
    assert bench.changes == {}                                             # the file is right already
    assert any("joint_2 → encoder στο κανάλι 1, η γωνία κατεβαίνει" in line for line in bench.summary)


def test_the_pis_started_is_not_a_result(bench):
    """Regression (bench 2026-11-17): the immediate «started» was taken for joint_1's result, joint_2
    was asked while joint_1 still ran, and the real result crashed Arm Studio."""
    first = bench.identify(bench.groups()[0])
    assert bench.handle({"id": first["id"], "op": "routine", "ok": True, "result": "ξεκίνησε"}) == []
    assert bench.running == "Αναγνώριση" and bench._current == "joint_1"
    bench.stop()
    assert bench.handle({"id": first["id"], "op": "routine", "ok": True, "result": {"moved": {"2": 3}}}) == []


def test_identify_finds_swapped_encoders_and_fixes_the_names(bench):
    group = bench.groups()[0]
    first = bench.identify(group)
    [second] = routine_done(bench, first, {"moved": {"1": 3.3, "2": 0.1}, "main": 1})
    routine_done(bench, second, {"moved": {"1": 0.0, "2": -3.0}, "main": 2})
    assert bench.changes["joints.joint_1.encoder"] == "enc_2" and bench.changes["joints.joint_2.encoder"] == "enc_1"
    bench.swap_names()                                                     # «Ανάποδα ονόματα»
    assert "joints.joint_1.encoder" not in bench.changes


def test_identify_refuses_too_little_or_two_encoders(bench):
    group = bench.groups()[0]
    first = bench.identify(group)
    [second] = routine_done(bench, first, {"moved": {"1": 0.4, "2": 0.9}, "main": 2})
    routine_done(bench, second, {"moved": {"1": 3.0, "2": 2.5}, "main": 1})
    assert bench.changes == {} and len([s for s in bench.summary if s.startswith("✖")]) == 2


def test_flip_reverses_the_signs_of_a_joint(bench):
    group = bench.groups()[0]
    first = bench.identify(group)
    [second] = routine_done(bench, first, {"moved": {"2": 3.0}, "main": 2})
    routine_done(bench, second, {"moved": {"1": -3.0}, "main": 1})
    bench.flip("joint_1")
    assert bench.changes["joints.joint_1.servos.servo_1"] == -1 and bench.changes["joints.joint_1.invert"] is True


def test_servo_and_joint_deadbands(bench):
    group = bench.groups()[0]
    first = bench.servo_deadbands(group)
    assert first["servo"] == "servo_1" and first["brake"] == ["servo_2"]
    [second] = routine_done(bench, first, {"down_us": 1410, "up_us": 1850})
    routine_done(bench, second, {"down_us": 1500, "up_us": 1710})
    assert bench.changes["servos.servo_1.deadband_us"] == [1410, 1850]
    assert bench.changes["servos.servo_1.neutral_us"] == 1630
    first = bench.joint_deadbands(group)
    assert first["channel"] == 2 and first["invert"] is False
    [second] = routine_done(bench, first, {"pos": 0.07, "neg": 0.09})
    routine_done(bench, second, {"pos": None, "neg": 0.1})
    assert bench.changes == {"joints.joint_1.deadband": [0.07, 0.09]}
    assert any(s.startswith("✖ joint_2") for s in bench.summary)


def test_gripper_pressure_stop_is_the_measurement(bench):
    """8β: «Διακοπή» does not cancel; the Pi answers with the voltages at that moment → max_v."""
    first = bench.gripper_pressure()
    assert first["name"] == "gripper_pressure" and bench.running == "Πίεση αρπάγης"
    assert bench.stop()["op"] == "stop" and bench.running == "Πίεση αρπάγης"      # still waiting
    routine_done(bench, first, {"reason": "stop", "volts": {"finger_1": 1.8, "finger_2": 1.65},
                                "position_deg": 12.0})
    assert bench.changes == {"force_sensors.finger_1.max_v": 1.8, "force_sensors.finger_2.max_v": 1.65}
    assert bench.running is None
    first = bench.gripper_pressure()
    routine_done(bench, first, {"reason": "safety", "volts": {"finger_1": 2.41}, "position_deg": 10.0})
    assert bench.changes == {} and bench.summary[0].startswith("✖ έφτασε το όριο ασφαλείας")
    first = bench.gripper_pressure()
    routine_done(bench, first, {"reason": "closed", "volts": {"finger_1": 0.94}, "position_deg": 0.0})
    assert bench.changes == {} and "χωρίς πίεση" in bench.summary[0]


def test_other_procedures_are_cancelled_by_stop(bench):
    first = bench.servo_deadbands(bench.groups()[0])
    bench.stop()
    assert bench.running is None and routine_done(bench, first, {"down_us": 1, "up_us": 2}) == []


def test_live_position_and_zero(bench):
    bench.handle({"op": "live", "ok": True, "result": {"2": {"raw_deg": 277.891, "status": "TOO_WEAK"}}})
    assert bench.position("joint_1") == 10.0
    assert bench.zero("joint_1", 90.0, -30, 50)
    assert bench.changes == {"joints.joint_1.zero_deg": zero_for(277.891, False, 90.0),
                             "joints.joint_1.limits_deg": [-30.0, 50.0]}
    assert not bench.zero("joint_2", 0.0, -90, 90)                        # no reading of channel 1


def test_drive_mixes_the_joints_with_the_signs_of_the_file(bench):
    request = bench.drive({"joint_1": 0.4, "joint_2": 0.0})
    assert request["servos"] == {"servo_1": 0.4, "servo_2": -0.4}
    request = bench.drive({"joint_1": 0.4, "joint_2": 0.4})
    assert request["servos"] == {"servo_1": 0.8, "servo_2": 0.0}


def test_errors_and_the_pi_leaving_on_its_own(bench):
    first = bench.identify(bench.groups()[0])
    bench.handle({"id": first["id"], "op": "routine", "ok": False, "error": "κανάλι 2: σταμάτησε να μετρά"})
    assert bench.running is None and bench.log[-1][0] == "error"
    bench.handle({"id": None, "op": "exit", "ok": True, "result": "καμία εντολή για > 5 s"})
    assert not bench.active and bench.ping() is None


@pytest.fixture
def panel(window):
    window.calibration._confirm = lambda text: True
    window._bridge.parameters_loaded.emit("/arm_calibration", params())
    return window.calibration


def test_pages_show_the_file(panel):
    assert panel.servos.rowCount() == 11 and panel.joints.rowCount() == 7
    row = [panel.servos.item(0, c).text() for c in range(7)]
    assert row == ["servo_1", "0", "1630", "1420", "1840", "βάση, κινητήρας A", "joint_1, joint_2"]
    joint_1 = [panel.joints.item(0, c).text() for c in range(5)]
    assert joint_1 == ["joint_1", "ναι", "βάση, στροφή", "servo_1:+1  servo_2:-1", "enc_1"]
    assert panel.encoders.item(0, 2).text() == "joint_1"


def test_edits_are_sent_all_at_once(panel, window):
    panel.servos.item(0, 2).setText("1625")                               # neutral
    panel.joints.item(1, 8).setText("80")                                 # joint_2 upper limit
    panel.apply_edits()
    node, values = window._bridge.atomic_sets[-1]
    assert node == "/arm_calibration"
    assert values == {"servos.servo_1.neutral_us": 1625, "joints.joint_2.limits_deg": [-90.0, 80.0]}
    panel.servos.item(0, 1).setText("κάτι")
    panel.apply_edits()
    assert "Δεν στάλθηκαν" in panel.status.text() and len(window._bridge.atomic_sets) == 1


def test_rejected_changes_are_shown(panel, window):
    window._bridge.parameters_set.emit("/arm_calibration", [("a", False, "κανάλι PCA 0: το έχουν servo_1, servo_2")])
    assert "κανάλι PCA 0" in panel.status.text()


def test_live_values_from_diagnostics(panel, window):
    window._bridge.diagnostics.emit([{"name": "encoder/joint_1", "level": 0, "message": "OK", "hardware_id": "",
                                      "values": {"raw_deg": "267.90", "position_deg": "0.01"}}])
    assert panel.joints.item(0, 11).text() == "0.01" and panel.encoders.item(0, 3).text() == "267.90"


def test_values_are_asked_again_while_none_came(window):
    """A reply of /arm_calibration can be lost (DDS): while the node runs, the panel asks again."""
    panel, b = window.calibration, window._bridge
    now = [100.0]
    panel._clock = lambda: now[0]
    panel.set_nodes(["/arm_calibration"])
    asked = b.param_requests.count("/arm_calibration")                     # the Parameters panel's
    now[0] += 1.0
    panel.set_nodes(["/arm_calibration"])
    assert b.param_requests.count("/arm_calibration") == asked             # not every second
    now[0] += 7.0
    panel.set_nodes(["/arm_calibration"])
    assert b.param_requests.count("/arm_calibration") == asked + 1
    b.parameters_loaded.emit("/arm_calibration", params())
    now[0] += 7.0
    panel.set_nodes(["/arm_calibration"])
    assert b.param_requests.count("/arm_calibration") == asked + 1         # loaded: no more


def test_joints_page_hides_the_details_until_asked(panel):
    assert panel.joints.isColumnHidden(5) and not panel.joints.isColumnHidden(11)
    panel.details.setChecked(True)
    assert not panel.joints.isColumnHidden(5)


def test_the_chosen_joint_moves_while_held_and_keys_do_the_same(panel, window):
    b = window._bridge
    panel.select_joint("joint_2")
    panel.hold_joint(1)
    assert b.identify_requests[-1] == {**b.identify_requests[-1], "op": "drive",
                                       "servos": {"servo_1": 0.25, "servo_2": 0.25}}
    assert panel._drive_timer.isActive()
    panel.release()
    assert not panel._drive_timer.isActive()
    from arm_gui.qt import QtCore, QtGui
    key = QtGui.QKeyEvent(QtCore.QEvent.KeyPress, QtCore.Qt.Key_Left, QtCore.Qt.NoModifier)
    panel.keyPressEvent(key)
    assert b.identify_requests[-1]["servos"] == {"servo_1": -0.25, "servo_2": -0.25}
    panel.keyReleaseEvent(QtGui.QKeyEvent(QtCore.QEvent.KeyRelease, QtCore.Qt.Key_Left, QtCore.Qt.NoModifier))
    assert not panel._drive_timer.isActive()
    panel.select_joint("joint_4")                                         # no servo channels: cannot move
    n = len(b.identify_requests)
    panel.hold_joint(1)
    assert len(b.identify_requests) == n and not panel._jogs[0].plus.isEnabled()


def test_joint_list_and_what_the_file_says(panel):
    names = [panel.joint_list.item(i).data(0x0100) for i in range(panel.joint_list.count())]
    assert names == ["joint_1", "joint_2", "joint_3", "joint_4", "joint_5", "joint_6", "gripper"]
    assert panel.joint == "joint_1" and "enc_1" in panel.file_view.text()
    panel.select_joint("gripper")
    assert not panel.gripper_row.isHidden() and panel.zero_row.isHidden()   # closed / open instead of zero


def test_progress_bar_of_each_joint(panel, window, tmp_path):
    from arm_gui import theme
    from arm_gui.panels.calibration_widgets import progress_colour, step_colour

    t = theme.current()
    colours = [step_colour(i, 6, t) for i in range(6)]               # graded: red → yellow → green
    assert colours[0] == t.error.lower() and colours[-1] == t.ok.lower() and len(set(colours)) == 6
    assert progress_colour(0, 6, t) == t.raised and progress_colour(3, 6, t) == colours[2]
    row = panel.joint_rows["joint_1"]
    assert row.name.text() == "Joint 1" and panel.joint_rows["gripper"].name.text() == "Αρπάγη"
    panel._progress_file = tmp_path / "progress.json"
    panel.next_step()                                     # nothing to keep: the file's values are accepted
    assert row.done == {0} and panel.step == 1
    panel.select_joint("joint_3")
    panel.encoder_choice.setCurrentIndex(panel.encoder_choice.findData("encoder:enc_4"))
    panel._encoder_chosen()
    panel.go_step(0)
    panel.next_step()                                     # a change waits: not done until kept
    assert panel.joint_rows["joint_3"].done == set()
    panel.go_step(0)
    panel.save_changes()
    node, values = window._bridge.atomic_sets[-1]
    window._bridge.parameters_set.emit(node, [(n, True, "") for n in values])
    assert panel.joint_rows["joint_3"].done == {0}
    for step in range(6):
        panel.mark_done("joint_1", step)
    assert t.ok in row.dot.styleSheet()
    assert '"joint_1": [\n  0,' in panel._progress_file.read_text()           # kept for next time


def test_arm_preview_moves_the_chosen_joint(panel):
    preview = panel.arm_preview
    panel.select_joint("joint_3")
    assert preview.joint == "joint_3"
    preview.phase = 0.25                                               # the swing at its widest
    assert preview.angles()["joint_3"] == preview.REST["joint_3"] + preview.AMPLITUDE
    assert preview.angles()["joint_2"] == preview.REST["joint_2"]       # the others stay
    jog = panel._jogs[0]
    jog.hovered.emit(-1)                                               # the mouse over «◀ Αρνητικά»
    preview.phase = 0.9
    assert preview.angles()["joint_3"] < preview.REST["joint_3"]
    jog.hovered.emit(0)
    assert preview.direction == 0
    tip = preview.points(preview.REST)[-1]
    assert tip[2] > 0.3 and math.hypot(tip[0], tip[1]) > 0.5           # a working pose, not upright
    preview.grab()                                                     # draws without errors


def test_encoder_search_shows_free_and_taken(panel, window):
    b = window._bridge
    panel.select_joint("joint_3")
    panel.do_scan()
    request = b.identify_requests[-1]
    assert request["op"] == "scan"
    reading = {"raw_deg": 10.0, "status": "OK"}
    b.identify_reply.emit({"id": request["id"], "op": "scan", "ok": True, "result": {
        "0": {"devices": ["PCA9685"], "encoder": None}, "1": {"devices": ["AS5600"], "encoder": reading},
        "2": {"devices": ["AS5600"], "encoder": reading}, "5": {"devices": ["AS5600"], "encoder": reading}}})
    owners = [panel.live_table.item(r, 3).text() for r in range(panel.live_table.rowCount())]
    assert owners == ["διαθέσιμος", "κατειλημμένος: Joint 2", "κατειλημμένος: Joint 1"]   # free first
    assert "1 διαθέσιμοι, 2 κατειλημμένοι" in panel.found_note.text()
    combo = panel.encoder_choice
    taken = combo.findData("channel:1")
    assert not combo.model().item(taken).isEnabled()                    # Joint 2's: cannot be chosen
    combo.setCurrentIndex(combo.findData("channel:5"))
    panel._encoder_chosen()
    assert panel.bench.changes == {"encoders.enc_3.channel": 5}           # joint_3's encoder moves to 5


def test_the_real_arm_from_the_fusion_meshes():
    from arm_gui.arm_mesh import ArmModel, share_dir

    if share_dir() is None:
        pytest.skip("arm_description not found")
    model = ArmModel()
    assert 3000 < model.triangle_count < 15000                          # simplified, still the arm
    upright = model.poses({})
    assert abs(upright["link_6"][2, 3] - 0.99) < 0.03                    # flange ~1 m up when vertical
    assert {"link_3", "link_6", "gripper_base"} <= model.moved_by("joint_3")
    assert "link_2" not in model.moved_by("joint_3")
    bent = model.poses({"joint_2": 0.6})
    assert bent["link_6"][2, 3] < upright["link_6"][2, 3] - 0.1           # the shoulder tilts the arm down
    tris, owners = model.triangles({})
    assert tris.shape == (model.triangle_count, 3, 3) and len(owners) == model.triangle_count


def test_the_gripper_opens_as_two_mirrored_parallelograms():
    import numpy as np
    from arm_gui.arm_mesh import ArmModel, share_dir

    if share_dir() is None:
        pytest.skip("arm_description not found")
    model = ArmModel()
    assert model.moved_by("gripper") == {"finger_1", "finger_2", "finger_1_shaft_down", "finger_1_shaft_up",
                                         "finger_2_shaft_down", "finger_2_shaft_up"}

    def in_gripper(angle):
        poses = model.poses({"gripper": angle})
        inverse = np.linalg.inv(poses["gripper_base"])
        return {name: inverse @ poses[name] for name in model.moved_by("gripper")}

    closed, opened = in_gripper(0.0), in_gripper(0.6)
    gap = lambda p: abs(p["finger_1"][1, 3] - p["finger_2"][1, 3])
    assert gap(opened) > gap(closed) + 0.04                              # the fingers move apart
    for finger in ("finger_1", "finger_2"):                              # without turning (parallelogram)
        assert np.allclose(opened[finger][:3, :3], closed[finger][:3, :3])
    moved = [opened[f][1, 3] - closed[f][1, 3] for f in ("finger_1", "finger_2")]
    assert moved[0] == pytest.approx(-moved[1])                          # mirror images


def test_preview_draws_the_real_arm(app):
    from arm_gui.panels.calibration_widgets import ArmPreview

    preview = ArmPreview()
    preview.load_model(wait=True)
    if not ArmPreview._model:
        pytest.skip("arm_description not found")
    preview.resize(220, 220)
    preview.show_joint("joint_5")
    preview.render_all()
    from arm_gui import theme

    frames = preview._frames[("joint_5", 0, preview.width(), preview.height(), theme.current().name)]
    assert all(f is not None for f in frames) and frames[0] != frames[7]   # it moves
    preview.grab()
    from arm_gui.qt import QtCore, QtGui

    def mouse(kind, x, y):
        return QtGui.QMouseEvent(kind, QtCore.QPointF(x, y), QtCore.Qt.LeftButton, QtCore.Qt.LeftButton,
                                 QtCore.Qt.NoModifier)

    preview.mousePressEvent(mouse(QtCore.QEvent.MouseButtonPress, 100, 100))
    preview.mouseMoveEvent(mouse(QtCore.QEvent.MouseMove, 150, 80))     # drag: turn and tilt
    preview.mouseReleaseEvent(mouse(QtCore.QEvent.MouseButtonRelease, 150, 80))
    import numpy as np

    home = ArmPreview._home_view()
    assert not np.allclose(preview._turn, home) and preview._frames == {}   # drawn again from the new side
    size = preview._fit[1]

    def drag(dx, dy, steps=10):
        preview.mousePressEvent(mouse(QtCore.QEvent.MouseButtonPress, 0, 0))
        for i in range(1, steps + 1):
            preview.mouseMoveEvent(mouse(QtCore.QEvent.MouseMove, dx * i / steps, dy * i / steps))
            image = preview.grab().toImage()                                  # never an empty (black) picture
            colours = {image.pixel(x, y) for x in range(20, 200, 4) for y in range(40, 200, 4)}
            assert len(colours) > 20
            assert preview._frames.get(("joint_5", 0, preview.width(), preview.height(),
                                        theme.current().name), [None]).count(None) > 0    # coarse while turning
        preview.mouseReleaseEvent(mouse(QtCore.QEvent.MouseButtonRelease, dx, dy))
        assert np.allclose(preview._turn @ preview._turn.T, np.eye(3)) and np.linalg.det(preview._turn) < 0

    preview.mouseDoubleClickEvent(mouse(QtCore.QEvent.MouseButtonDblClick, 150, 80))
    assert np.allclose(preview._turn, home) and home[2, 2] < 0               # seen from above
    drag(0, -200)                                                             # over and under: no stop
    assert preview._turn[2, 2] > 0.5                                          # now from below
    drag(0, -400)
    drag(600, 150)                                                            # all the way round
    assert preview._fit[1] == size                                            # turning does not zoom


def test_gripper_steps_sensors_and_live_pressure(panel, window):
    b = window._bridge
    panel.select_joint("gripper")
    assert panel.step_buttons[4].text().endswith("Άνοιγμα")
    assert panel.step_buttons[5].text().endswith("Πίεση") and not panel.force_box.isHidden()
    panel.do_scan()
    b.identify_reply.emit({"id": b.identify_requests[-1]["id"], "op": "scan", "ok": True, "result": {
        "0": {"devices": ["PCA9685"], "encoder": None},
        "6": {"devices": ["AS5600", "ADS1115"], "encoder": {"raw_deg": 5.0, "status": "OK"}}}})
    assert panel.adc_choice.currentData() == 6                            # the ADS1115 found
    panel.do_read_adc()
    request = b.identify_requests[-1]
    assert request == {**request, "op": "adc", "channel": 6}
    b.identify_reply.emit({"id": request["id"], "op": "adc", "ok": True, "result": {
        "0": {"volts": 0.12, "status": "OK"}, "1": {"volts": 1.80, "status": "OK"},
        "2": {"volts": None, "status": "NO_RESPONSE"}, "3": {"volts": None, "status": "NO_RESPONSE"}}})
    assert panel.adc_values[1].text() == "A1: 1.80 V" and panel.adc_values[2].text() == "A2: —"
    panel.finger_inputs["finger_1"].setCurrentIndex(1)
    panel._force_edited()
    assert panel.bench.changes["force_sensors.finger_1.adc_channel"] == 6
    assert panel.bench.changes["force_sensors.finger_1.input"] == 1
    panel.bench.running, panel.bench._current = "Πίεση", "gripper"           # 8β running on the Pi
    b.identify_reply.emit({"id": 9, "op": "sample", "ok": True,
                           "result": {"position_deg": 12.5, "volts": {"finger_1": 0.9, "finger_2": 1.1}}})
    assert panel.pressure_now["finger_2"].text() == "1.10 V" and panel.pressure_now["position"].text() == "+12.5°"
    panel.select_joint("joint_1")
    assert panel.force_box.isHidden() and panel.step_buttons[4].text().endswith("Μηδέν")


def test_encoder_and_servos_are_chosen_by_hand(panel):
    panel.select_joint("joint_3")
    panel.encoder_choice.setCurrentIndex(panel.encoder_choice.findData("encoder:enc_4"))
    panel._encoder_chosen()
    assert panel.bench.changes == {"joints.joint_3.encoder": "enc_4"}
    channel, direction = panel._servo_edits["servo_4"]
    channel.setValue(5)
    direction.setCurrentIndex(0)                                          # +1 instead of the file's −1
    assert panel.bench.changes["servos.servo_4.channel"] == 5
    assert panel.bench.changes["joints.joint_3.servos.servo_4"] == 1
    channel.setValue(3)                                                   # back to the file: no change
    assert "servos.servo_4.channel" not in panel.bench.changes


def test_servo_deadband_steps_reach_the_graph(panel, window):
    b = window._bridge
    panel.go_step(panel.STEP_SERVO_BAND)
    panel._routine(panel.bench.servo_deadbands)
    first = b.identify_requests[-1]
    assert first["op"] == "routine" and first["name"] == "servo_deadband" and first["servo"] == "servo_1"
    for pulse, moved in ((1640, 0.0), (1650, 0.1), (1660, 0.6)):
        b.identify_reply.emit({"id": first["id"], "op": "sample", "ok": True,
                               "result": {"pulse_us": pulse, "moved_deg": moved, "direction": 1}})
    assert [s["pulse_us"] for s in panel.band_chart.samples] == [1640, 1650, 1660]
    assert panel.band_now["pulse"].text() == "1660 µs" and panel.band_now["servo"].text() == "servo_1"
    b.identify_reply.emit({"id": first["id"], "op": "routine", "ok": True,
                           "result": {"down_us": 1500, "up_us": 1660}})
    assert panel.band_table.item(0, 3).text() == "1580 µs"


def test_limits_from_where_the_joint_is(panel, window):
    window._bridge.identify_reply.emit({"id": None, "op": "live", "ok": True,
                                        "result": {"2": {"raw_deg": 300.0, "status": "OK"}}})
    panel.go_step(panel.STEP_LIMITS)
    panel._limit_here(panel.upper)
    assert round(panel.upper.value(), 1) == 32.1                          # 300 − 267.891
    panel.do_limits()
    assert panel.bench.changes == {"joints.joint_1.limits_deg": [-30.0, 32.11]}


def test_restart_of_the_driver_after_a_channel_change(window, tmp_path, monkeypatch):
    monkeypatch.setenv("ARM_DATA_DIR", str(tmp_path))
    window.connection._host.setText("10.42.0.116")
    window.connection._user.setText("fotis")
    window.connection._on_edited()
    window.confirm = lambda *_: True
    window.calibration.restart_driver_requested.emit()
    assert window._processes.started[-1][-1].endswith("docker compose restart")


def test_identify_then_save_from_the_panel(panel, window):
    b = window._bridge
    panel.go_step(1)
    panel.do_identify()
    first = b.identify_requests[-1]
    assert first["op"] == "routine" and "Αναγνώριση" in panel.mode.text()
    b.identify_reply.emit({"id": first["id"], "op": "routine", "ok": True, "result": {"moved": {"1": 3.3}}})
    second = b.identify_requests[-1]
    b.identify_reply.emit({"id": second["id"], "op": "routine", "ok": True, "result": {"moved": {"2": 3.0}}})
    assert panel.save_button.isEnabled()
    panel.save_changes()
    node, values = b.atomic_sets[-1]
    assert values["joints.joint_1.encoder"] == "enc_2"
    b.parameters_set.emit(node, [(n, True, "") for n in values])
    assert b.triggers[-1] == "/arm_calibration/save" and not panel.save_button.isEnabled()


def test_live_table_and_zero_from_the_panel(panel, window):
    b = window._bridge
    b.identify_reply.emit({"id": None, "op": "live", "ok": True,
                           "result": {"1": {"raw_deg": 112.676, "status": "OK"},
                                      "2": {"raw_deg": 277.891, "status": "TOO_WEAK"}}})
    rows = {panel.live_table.item(r, 3).text(): panel.live_table.item(r, 1).text()
            for r in range(panel.live_table.rowCount())}
    assert rows == {"κατειλημμένος: Joint 2": "112.7", "αυτή η άρθρωση": "277.9"}
    assert panel._jogs[0].angle.text() == "+10.0°"                        # joint_1, the one chosen
    panel.go_step(panel.STEP_ZERO)
    panel.select_joint("joint_2")
    assert (panel.lower.value(), panel.upper.value()) == (-90.0, 40.0)     # joint_2's limits
    panel.select_joint("joint_1")
    assert (panel.lower.value(), panel.upper.value()) == (-30.0, 50.0)
    panel.zero_angle.setValue(0.0)
    panel.do_zero()
    assert panel.bench.changes["joints.joint_1.zero_deg"] == 277.891


def test_wizard_steps_and_power(panel):
    assert panel.tabs.tabText(0) == "Οδηγός" and panel.step == 0 and "σβηστό" in panel.power.text()
    panel.go_step(1)
    assert "ΑΝΑΜΜΕΝΟ" in panel.power.text()
    panel.go_step(99)
    assert panel.step == len(panel.STEPS) - 1


def test_motion_is_set_from_the_joints_page(panel, window):
    assert panel.joints.item(0, 13).text() == "yaw" and panel.joints.item(2, 13).text() == "pitch"
    assert panel.joints.item(6, 13).text() == "—"                        # gripper: no motion
    panel.joints.item(2, 13).setText("roll")
    panel.apply_edits()
    assert window._bridge.atomic_sets[-1][1] == {"joints.joint_3.motion": "roll"}


def test_a_silent_pi_is_said_once_and_cleared_by_a_reply():
    """Driver stopped (e.g. for teleop.py): requests go nowhere. After PI_SILENT_S it is said, once."""
    from arm_gui import calibration as c

    now = [0.0]
    bench = Bench(clock=lambda: now[0])
    bench.scan()
    now[0] = c.PI_SILENT_S - 0.5
    assert not bench.silent
    now[0] = c.PI_SILENT_S + 0.5
    assert bench.silent and bench.silent
    assert sum("δεν απαντά" in text for _, text in bench.log) == 1
    bench.handle({"id": None, "op": "live", "ok": True, "result": {}})
    assert not bench.silent and bench.waiting_since is None
    bench.handle({"id": 9, "op": "scan", "ok": False, "error": "το I²C το χρησιμοποιεί άλλο πρόγραμμα"})
    assert bench.log[-1] == ("error", "το I²C το χρησιμοποιεί άλλο πρόγραμμα")


def test_full_meshes_for_opengl_are_reduced_and_cached(tmp_path, monkeypatch):
    import numpy as np
    from arm_gui import arm_detail
    from arm_gui.arm_mesh import share_dir

    grid = np.array([[[x, y, 0], [x + 1, y, 0], [x, y + 1, 0]] for x in range(40) for y in range(40)], dtype=float)
    small, kept = arm_detail.reduce(grid, 4.0)
    assert 0 < len(kept) < len(grid) and small.shape == (len(kept), 3, 3)
    assert arm_detail.reduce(grid, 0.01)[1].tolist() == list(range(len(grid)))          # fine enough: nothing is lost
    if share_dir() is None or not (share_dir() / "meshes").is_dir():
        pytest.skip("arm_description not built")
    monkeypatch.setenv("ARM_DATA_DIR", str(tmp_path / "data"))
    built = []
    real = arm_detail.build
    monkeypatch.setattr(arm_detail, "build", lambda *a, **k: built.append(1) or real(*a, cell=0.01))
    first = arm_detail.load()
    again = arm_detail.load()
    assert len(built) == 1 and set(first) == set(again) and "finger_1" in first
    assert all((first[n] == again[n]).all() and len(first[n]) % 3 == 0 for n in first)
    arm_detail.cache_file().write_bytes(b"broken")
    assert set(arm_detail.load()) == set(first) and len(built) == 2


def test_preview_draws_without_opengl(app, monkeypatch):
    """No OpenGL (as here), or a driver that gives up in the middle: QPainter draws, nothing breaks."""
    from arm_gui.gl_renderer import GLRenderer
    from arm_gui.panels import calibration_widgets as cw

    preview = cw.ArmPreview()
    preview.load_model(wait=True)
    if not cw.ArmPreview._model:
        pytest.skip("arm_description not found")

    class Broken:
        def upload(self, _meshes):
            raise RuntimeError("out of memory")

    monkeypatch.setattr(GLRenderer, "_tried", True)
    monkeypatch.setattr(GLRenderer, "_shared", Broken())
    monkeypatch.setattr(cw.ArmPreview, "_detail", {"link_1": None})
    preview.resize(220, 220)
    preview.show_joint("joint_3")
    image = preview.grab().toImage()
    assert GLRenderer.get() is None and len({image.pixel(x, y) for x in range(20, 200, 4) for y in range(40, 200, 4)}) > 20
