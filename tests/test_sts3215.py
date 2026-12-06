"""STS3215 register decoders and the power-on evaluation (ported from NI-RUA)."""

import unittest

from roboharness.executor.sts3215 import (
    ENCODER_RESOLUTION_RAD,
    STS_STATUS_ADDR,
    STS_STATUS_LENGTH,
    decode_sts_status_block,
    decode_status_blocks,
    power_on_report,
    sts_current_ma,
    sts_load_pct,
)


def block(load=0x0064, voltage=120, temperature=35, current=0x0010):
    """One 11-byte status block: load LE, voltage 0.1 V, degC, 5 unused, current LE."""
    return bytes([load & 0xFF, (load >> 8) & 0xFF, voltage, temperature,
                  0, 0, 0, 0, 0, current & 0xFF, (current >> 8) & 0xFF])


def telemetry(**overrides):
    values = {"temperature_c": 35.0, "load": 10.0, "voltage_v": 12.0, "current_ma": 104.0}
    values.update(overrides)
    return values


class TestSts3215Decoders(unittest.TestCase):
    def test_register_facts(self):
        self.assertAlmostEqual(ENCODER_RESOLUTION_RAD, 2 * 3.141592653589793 / 4096)
        self.assertEqual((STS_STATUS_ADDR, STS_STATUS_LENGTH), (60, 11))

    def test_load_is_sign_magnitude_in_tenth_percent(self):
        self.assertEqual(sts_load_pct(0x04C8), -20.0)
        self.assertEqual(sts_load_pct(0x0064), 10.0)
        self.assertEqual(sts_load_pct(0), 0.0)

    def test_current_is_sign_magnitude_in_milliamps(self):
        self.assertEqual(sts_current_ma(0x8010), -104.0)
        self.assertEqual(sts_current_ma(0x0010), 104.0)
        self.assertEqual(sts_current_ma(0x8000), 0.0)  # direction bit, zero magnitude

    def test_block_decode_fields(self):
        decoded = decode_sts_status_block(block(load=0x04C8, voltage=118,
                                                temperature=41, current=0x8010))
        self.assertEqual(decoded, {"temperature_c": 41.0, "load": -20.0,
                                   "voltage_v": 11.8, "current_ma": -104.0})

    def test_block_accepts_lists_and_bytearrays(self):
        self.assertEqual(decode_sts_status_block(list(block(temperature=30))),
                         decode_sts_status_block(bytearray(block(temperature=30))))

    def test_stale_short_or_long_reply_is_rejected(self):
        for length in (0, 1, 2, 3, 10, 12):
            self.assertIsNone(decode_sts_status_block(bytes(length)), length)
        for junk in (None, 11, "0" * 11):
            self.assertIsNone(decode_sts_status_block(junk), junk)

    def test_one_block_per_named_joint_or_refuse(self):
        blocks = {"shoulder_pan": block(), "gripper": block(temperature=50)}
        self.assertEqual(set(decode_status_blocks(blocks, ("shoulder_pan", "gripper"))),
                         {"shoulder_pan", "gripper"})
        with self.assertRaisesRegex(ValueError, "elbow_flex"):
            decode_status_blocks(blocks, ("shoulder_pan", "elbow_flex"))
        with self.assertRaisesRegex(ValueError, "wrist_roll"):
            decode_status_blocks({**blocks, "wrist_roll": b"\x00\x00"}, ("wrist_roll",))
        with self.assertRaisesRegex(ValueError, "shoulder_pan"):
            decode_status_blocks(None, ("shoulder_pan",))


class TestPowerOnReport(unittest.TestCase):
    def test_healthy_bus_passes(self):
        report = power_on_report({"shoulder_pan": telemetry(), "gripper": telemetry(temperature=59.9)})
        self.assertTrue(report["ok"])
        self.assertIsNone(report["error"])
        self.assertEqual([check["name"] for check in report["checks"]],
                         ["supply_voltage", "temperature"])
        self.assertTrue(all(check["ok"] for check in report["checks"]))

    def test_voltage_outside_range_fails_and_names_the_joint(self):
        for voltage in (10.4, 13.6):
            report = power_on_report({"shoulder_pan": telemetry(),
                                      "elbow_flex": telemetry(voltage_v=voltage)})
            self.assertFalse(report["ok"])
            self.assertEqual(report["error"], "supply_voltage_out_of_range")
            self.assertIn("elbow_flex", report["detail"])
            self.assertIn("%s" % voltage, report["detail"])

    def test_overtemperature_fails(self):
        report = power_on_report({"gripper": telemetry(temperature_c=60.1)})
        self.assertFalse(report["ok"])
        self.assertEqual(report["error"], "servo_overtemperature")
        self.assertIn("60.1", report["detail"])

    def test_voltage_failure_outranks_temperature(self):
        report = power_on_report({"gripper": telemetry(voltage_v=9.0, temperature_c=90.0)})
        self.assertEqual(report["error"], "supply_voltage_out_of_range")
        self.assertEqual([check["ok"] for check in report["checks"]], [False, False])

    def test_no_telemetry_is_not_a_pass(self):
        report = power_on_report({})
        self.assertFalse(report["ok"])
        self.assertEqual(report["error"], "no_telemetry")

    def test_limits_can_be_overridden(self):
        strict = power_on_report({"gripper": telemetry(temperature_c=45.0)}, max_temperature_c=40.0)
        self.assertEqual(strict["error"], "servo_overtemperature")


if __name__ == "__main__":
    unittest.main()
