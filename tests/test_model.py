import importlib.util
from datetime import datetime, timezone
from pathlib import Path
import unittest

spec = importlib.util.spec_from_file_location("model", Path(__file__).parents[1] / "custom_components/printer_pair_monitor/model.py")
model = importlib.util.module_from_spec(spec)
spec.loader.exec_module(model)


class JobTests(unittest.TestCase):
    def row(self, status="running", unit="min", **fields):
        return model.normalize("fixture-a", "Workshop", {"print_status": status, **fields}, unit, 1000, 1100)

    def test_zero_progress_with_positive_estimate(self):
        row = self.row(unit="h", print_progress="0", remaining_time=".5")
        self.assertEqual((row["phase"], row["percent"], row["minutes"]), ("Printing", 0, 30))

    def test_stale_failed_status_at_start(self):
        row = self.row("failed", stage="printing", print_progress="0", remaining_time="36")
        self.assertEqual((row["phase"], row["minutes"]), ("Preparing", 36))
        self.assertEqual(self.row("failed", stage="printing", print_progress="51")["phase"], "Stopped")

    def test_missing_or_invalid_estimates(self):
        for value in ("unknown", "", "unavailable", "nan", "inf", "-1", "0"):
            self.assertIsNone(self.row(remaining_time=value)["minutes"])
        self.assertIsNone(self.row(unit=None, remaining_time="1")["minutes"])

    def test_current_task_is_independent_of_gcode_path(self):
        fields = {"subtask_name": "Tube / Coupler + lid", "gcode_file": "/Metadata/plate_2.gcode"}
        for phase in ("running", "pause", "prepare"):
            self.assertEqual(self.row(phase, **fields)["taskName"], fields["subtask_name"])
        for phase in ("finish", "idle"):
            self.assertNotIn("taskName", self.row(phase, **fields))
        for missing in ("", "unavailable", "N/A", "PLATE_2.GCODE", "/Metadata/plate_1.gcode"):
            self.assertNotIn("taskName", self.row(**(fields | {"subtask_name": missing})))

    def test_ha_display_units(self):
        for unit, value in (("h", "1.5"), ("min", "90"), ("s", "5400")):
            self.assertEqual(self.row(unit=unit, remaining_time=value)["minutes"], 90)

    def test_job_source_does_not_gate_start(self):
        for job in ("", "sdcard/part.gcode", "unknown"):
            self.assertEqual(self.row(gcode_file=job)["phase"], "Printing")

    def test_full_calibration_job_and_normal_job_preflight(self):
        file = "/cache/new_machine_auto_cali_for_user.gcode"
        self.assertEqual(self.row(gcode_file=file)["phase"], "Calibrating")
        self.assertEqual(self.row("finish", gcode_file=file)["phase"], "Calibrated")
        self.assertEqual(self.row(gcode_file="case.gcode", stage="calibrating_extrusion_flow")["phase"], "Printing")

    def test_new_start_can_precede_status(self):
        recent = datetime.fromtimestamp(1080, timezone.utc).isoformat()
        self.assertEqual(self.row("finish", start_time=recent, print_progress="0")["phase"], "Preparing")
        self.assertEqual(self.row("finish")["phase"], "Done")

    def test_pause_cause(self):
        for stage, error, result in (("paused_user", "off", "Manual pause"),
                                     ("paused_user_gcode", "on", "G-code pause"),
                                     ("paused_nozzle_clog", "off", "Fault pause"),
                                     ("unknown", "on", "Fault pause"), ("unknown", "off", "Paused")):
            self.assertEqual(self.row("pause", stage=stage, print_error=error)["phase"], result)

    def test_error_changes_without_losing_pause_cause(self):
        for stage in ("paused_user", "paused_user_gcode"):
            normal = self.row("pause", stage=stage, print_error="off")
            fault = self.row("pause", stage=stage, print_error="on")
            self.assertTrue(fault["printError"])
            self.assertNotIn("printError", normal)
            self.assertEqual(normal["phase"], fault["phase"])
        self.assertNotIn("printError", self.row("running", stage="printing", print_error="on"))

    def test_unknown_diagnostic_alone_does_not_fault_running_job(self):
        self.assertEqual(self.row(print_error="on", hms_code="fixture-unknown")["phase"], "Printing")

    def test_unknown_is_not_offline(self):
        self.assertEqual(self.row("unavailable")["phase"], "Status unknown")
        self.assertEqual(self.row("offline")["phase"], "Offline")

    def test_identity_and_disabled_camera(self):
        self.assertEqual(model.identifier(" abc "), model.identifier("ABC"))
        self.assertNotEqual(model.identifier("ABC"), model.identifier("DEF"))
        self.assertFalse(self.row()["camera"])

    def test_only_current_reported_pause_diagnostics_are_used(self):
        attrs = {"error":"Filament ran out", "code":"0700_8000"}
        self.assertEqual(self.row("pause", print_error="on", error_attributes=attrs)["pauseReason"],
                         "Filament ran out (0700_8000)")
        self.assertEqual(self.row("pause", print_error="on", error_attributes={"code":attrs["code"]})["pauseReason"],
                         "Error 0700_8000")
        self.assertEqual(self.row("pause", stage="paused_nozzle_clog", print_error="off",
                                  error_attributes=attrs)["pauseReason"], "Nozzle clog")
        self.assertNotIn("pauseReason", self.row("pause", print_error="off", error_attributes=attrs))
