import datetime
import unittest

from wattpilot_mqtt_bridge.commands import PayloadError, parse_departure, parse_energy_wh


class DepartureTest(unittest.TestCase):
    def test_valid(self) -> None:
        self.assertEqual(parse_departure("06:00"), datetime.time(6, 0))
        self.assertEqual(parse_departure(" 23:59 "), datetime.time(23, 59))
        self.assertEqual(parse_departure("00:00"), datetime.time(0, 0))

    def test_invalid(self) -> None:
        for bad in ("", "6:00", "24:00", "12:60", "12:5", "12-30", "0600", "06:00:00", "abc", "06:00 pm"):
            with self.assertRaises(PayloadError, msg=bad):
                parse_departure(bad)


class EnergyTest(unittest.TestCase):
    def test_kwh_to_wh(self) -> None:
        self.assertEqual(parse_energy_wh("21.6"), 21600)
        self.assertEqual(parse_energy_wh("21,6"), 21600)
        self.assertEqual(parse_energy_wh("0"), 0)
        self.assertEqual(parse_energy_wh("100"), 100000)
        self.assertEqual(parse_energy_wh("12.3456"), 12346)  # rounded to whole Wh
        self.assertEqual(parse_energy_wh("0.0005"), 1)

    def test_integer_type(self) -> None:
        self.assertIsInstance(parse_energy_wh("21.6"), int)

    def test_limits_and_garbage(self) -> None:
        for bad in ("100.1", "101", "-1", "", "abc", "nan", "inf", "1e3", "1.2.3", "21,6kWh", "99999"):
            with self.assertRaises(PayloadError, msg=bad):
                parse_energy_wh(bad)


class NextTripSecondsTest(unittest.TestCase):
    def test_rule(self) -> None:
        from wattpilot_mqtt_bridge.commands import next_trip_seconds

        six = datetime.time(6, 0)
        self.assertEqual(next_trip_seconds(six, 1, False), 21600)
        self.assertEqual(next_trip_seconds(six, 1, True), 25200)
        self.assertEqual(next_trip_seconds(six, 2, True), 25200)
        self.assertEqual(next_trip_seconds(six, 0, True), 21600)
        self.assertEqual(next_trip_seconds(six, None, True), 21600)


class BoolTest(unittest.TestCase):
    def test_accepted(self) -> None:
        from wattpilot_mqtt_bridge.commands import parse_bool

        for t in ("true", "TRUE", "True", "1", "on", "ON", " On "):
            self.assertIs(parse_bool(t), True, t)
        for f in ("false", "FALSE", "0", "off", "Off"):
            self.assertIs(parse_bool(f), False, f)

    def test_rejected(self) -> None:
        from wattpilot_mqtt_bridge.commands import parse_bool

        for bad in ("", "yes", "no", "2", "-1", "truee", "null", "t"):
            with self.assertRaises(PayloadError, msg=bad):
                parse_bool(bad)
