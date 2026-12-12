"""Tests for check_homeassistant: the plugin runs against a mock Home Assistant on localhost."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.join(os.path.dirname(HERE), "check_homeassistant")

OK, WARNING, CRITICAL, UNKNOWN = 0, 1, 2, 3
TOKEN = "s3cr3t-test-token-0123456789"


def state(entity_id, value, **attributes):
    return {"entity_id": entity_id, "state": value, "attributes": attributes}


def update(entity_id, value, title, old, new, name=None):
    return state(entity_id, value, friendly_name=name or title, title=title,
                 installed_version=old, latest_version=new)


class Mock:
    """Answers like Home Assistant's REST API for the paths the plugin uses."""

    def __init__(self):
        self.config = {"version": "2026.11.2", "state": "RUNNING", "components": ["a", "b", "c"],
                       "safe_mode": False, "recovery_mode": False, "latitude": 1.0}
        self.states = []
        self.entries = []
        self.token = TOKEN
        self.running = "API running."
        mock = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, code, body):
                data = json.dumps(body).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                if self.headers.get("Authorization") != "Bearer " + mock.token:
                    return self.reply(401, {"message": "401: Unauthorized"})
                path = self.path.split("?")[0]
                if path == "/api/":
                    return self.reply(200, {"message": mock.running})
                if path == "/api/config":
                    return self.reply(200, mock.config)
                if path == "/api/states":
                    return self.reply(200, mock.states)
                if path.startswith("/api/states/"):
                    wanted = path[len("/api/states/"):]
                    for item in mock.states:
                        if item["entity_id"] == wanted:
                            return self.reply(200, item)
                    return self.reply(404, {"message": "Entity not found."})
                if path == "/api/config/config_entries/entry":
                    return self.reply(200, mock.entries)
                return self.reply(404, {"message": "not found"})

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.mock = Mock()
        self.temp = tempfile.TemporaryDirectory()
        self.token_file = os.path.join(self.temp.name, "ha.token")
        with open(self.token_file, "w") as handle:
            handle.write(TOKEN + "\n")

    def tearDown(self):
        self.mock.close()
        self.temp.cleanup()

    def run_check(self, mode, *args, token_file=True, env=None):
        command = [sys.executable, "-B", PLUGIN, mode, "-H", "127.0.0.1", "-p", str(self.mock.port), "-t", "5"]
        if token_file:
            command += ["-f", self.token_file]
        result = subprocess.run(command + list(args), capture_output=True, text=True,
                                env=dict(os.environ, **(env or {})))
        self.assertNotIn(TOKEN, result.stdout + result.stderr, "the token must never be printed")
        return result.returncode, result.stdout.strip()


class HealthTests(Base):
    def test_ok(self):
        code, out = self.run_check("health")
        self.assertEqual(code, OK, out)
        self.assertIn("version 2026.11.2, RUNNING, 3 components", out)
        self.assertIn("components=3;;;0", out)

    def test_not_running_is_critical(self):
        self.mock.config["state"] = "STARTING"
        code, out = self.run_check("health")
        self.assertEqual(code, CRITICAL, out)

    def test_safe_mode_is_a_warning(self):
        self.mock.config["safe_mode"] = True
        code, out = self.run_check("health")
        self.assertEqual(code, WARNING, out)
        self.assertIn("safe mode", out)

    def test_wrong_message_is_critical(self):
        self.mock.running = "nope"
        self.assertEqual(self.run_check("health")[0], CRITICAL)

    def test_rejected_token_is_unknown(self):
        self.mock.token = "other"
        code, out = self.run_check("health")
        self.assertEqual(code, UNKNOWN, out)
        self.assertIn("rejected", out)

    def test_no_token_is_unknown(self):
        code, out = self.run_check("health", token_file=False)
        self.assertEqual(code, UNKNOWN, out)

    def test_token_from_the_environment(self):
        code, out = self.run_check("health", token_file=False, env={"HOMEASSISTANT_TOKEN_FILE": self.token_file})
        self.assertEqual(code, OK, out)
        code, out = self.run_check("health", token_file=False, env={"HOMEASSISTANT_TOKEN": TOKEN})
        self.assertEqual(code, OK, out)

    def test_server_down_is_critical(self):
        self.mock.close()
        code, out = self.run_check("health")
        self.assertEqual(code, CRITICAL, out)
        self.mock = Mock()  # for tearDown

    def test_response_time_threshold(self):
        code, out = self.run_check("health", "-w", "0:0.0000001")
        self.assertEqual(code, WARNING, out)


class UpdatesTests(Base):
    def setUp(self):
        super().setUp()
        self.mock.states = [
            update("update.core", "on", "Home Assistant Core", "2026.11.2", "2026.11.3", "Home Assistant Core Update"),
            update("update.esp1", "on", "ESPHome", "1", "2", "Attic Firmware"),
            update("update.esp2", "on", "ESPHome", "1", "2", "Wohnzimmer Firmware"),
            update("update.os", "off", "Home Assistant OS", "17", "17"),
            state("sensor.other", "5"),
        ]

    def test_pending_updates_are_a_warning_by_name(self):
        code, out = self.run_check("updates")
        self.assertEqual(code, WARNING, out)
        self.assertIn("3 of 4 updates available", out)
        self.assertIn("Attic Firmware 1 -> 2", out)
        self.assertIn("Wohnzimmer Firmware 1 -> 2", out)
        self.assertIn("pending=3;;;0;4", out)

    def test_none_pending(self):
        for item in self.mock.states:
            if item["entity_id"].startswith("update."):
                item["state"] = "off"
        code, out = self.run_check("updates")
        self.assertEqual(code, OK, out)
        self.assertIn("no update pending", out)

    def test_exclude(self):
        code, out = self.run_check("updates", "-x", "update.esp*")
        self.assertIn("1 of 2 updates available", out)
        code, out = self.run_check("updates", "-x", "update.esp*", "-x", "update.core")
        self.assertEqual(code, OK, out)

    def test_thresholds(self):
        self.assertEqual(self.run_check("updates", "-w", "5")[0], OK)
        self.assertEqual(self.run_check("updates", "-w", "2")[0], WARNING)
        self.assertEqual(self.run_check("updates", "-w", "5", "-c", "2")[0], CRITICAL)

    def test_cut_off(self):
        self.mock.states = [update("update.u%d" % i, "on", "T%d" % i, "1", "2") for i in range(8)]
        code, out = self.run_check("updates")
        self.assertIn("and 3 more", out)
        code, out = self.run_check("updates", "-v")
        self.assertNotIn("more", out)


class UnavailableTests(Base):
    def setUp(self):
        super().setUp()
        self.mock.states = [state("sensor.a", "unavailable"), state("sensor.b", "unavailable"),
                            state("switch.c", "unavailable", friendly_name="Pump"), state("sensor.d", "unknown"),
                            state("sensor.e", "1")]

    def test_report_only_without_thresholds(self):
        code, out = self.run_check("unavailable")
        self.assertEqual(code, OK, out)
        self.assertIn("3 of 5 entities unavailable", out)

    def test_thresholds(self):
        self.assertEqual(self.run_check("unavailable", "-w", "2")[0], WARNING)
        self.assertEqual(self.run_check("unavailable", "-w", "2", "-c", "2")[0], CRITICAL)
        self.assertEqual(self.run_check("unavailable", "-w", "3")[0], OK)

    def test_unknown_counts_with_the_flag(self):
        code, out = self.run_check("unavailable", "--unknown")
        self.assertIn("4 of 5 entities unavailable or unknown", out)

    def test_exclude_by_id_or_name(self):
        code, out = self.run_check("unavailable", "-x", "sensor.*")
        self.assertIn("1 of 1 entities unavailable", out)
        code, out = self.run_check("unavailable", "-x", "Pump")
        self.assertIn("2 of 4 entities unavailable", out)


class BatteryTests(Base):
    def setUp(self):
        super().setUp()
        self.mock.states = [
            state("sensor.phone_battery", "83", device_class="battery", friendly_name="Phone battery"),
            state("sensor.door_battery", "15", device_class="battery", friendly_name="Door battery"),
            state("sensor.dead_battery", "5", device_class="battery", friendly_name="Dead battery"),
            state("sensor.gone_battery", "unavailable", device_class="battery"),
            state("sensor.temp", "21", device_class="temperature"),
        ]

    def test_defaults_warn_below_20_and_critical_below_10(self):
        code, out = self.run_check("battery")
        self.assertEqual(code, CRITICAL, out)
        self.assertIn("2 of 3 batteries low", out)
        self.assertIn("Dead battery 5%", out)
        self.assertIn("(1 unavailable)", out)
        self.assertIn("sensor.phone_battery=83%;20;10;0;100", out)

    def test_ok_when_all_are_fine(self):
        self.mock.states = self.mock.states[:1]
        code, out = self.run_check("battery")
        self.assertEqual(code, OK, out)
        self.assertIn("lowest 83%", out)

    def test_custom_thresholds(self):
        self.mock.states = self.mock.states[:2]
        self.assertEqual(self.run_check("battery", "-w", "90:", "-c", "50:")[0], CRITICAL)
        self.assertEqual(self.run_check("battery", "-w", "10:", "-c", "5:")[0], OK)

    def test_binary_sensor_on_means_low(self):
        self.mock.states = [state("binary_sensor.smoke_battery", "on", device_class="battery",
                                  friendly_name="Smoke detector battery")]
        code, out = self.run_check("battery")
        self.assertEqual(code, WARNING, out)
        self.assertIn("Smoke detector battery is low", out)

    def test_exclude(self):
        code, out = self.run_check("battery", "-x", "sensor.dead*", "-x", "sensor.door*")
        self.assertEqual(code, OK, out)

    def test_no_batteries(self):
        self.mock.states = [state("sensor.temp", "21")]
        code, out = self.run_check("battery")
        self.assertEqual(code, OK, out)
        self.assertIn("no battery entity", out)


class IntegrationsTests(Base):
    def entry(self, domain, value, **extra):
        item = {"domain": domain, "title": domain.title(), "state": value, "disabled_by": None, "reason": None}
        item.update(extra)
        return item

    def test_all_loaded(self):
        self.mock.entries = [self.entry("a", "loaded"), self.entry("b", "loaded")]
        code, out = self.run_check("integrations")
        self.assertEqual(code, OK, out)
        self.assertIn("all 2 integrations loaded", out)

    def test_setup_error_is_critical_with_the_reason(self):
        self.mock.entries = [self.entry("a", "loaded"), self.entry("b", "setup_error", reason="no route")]
        code, out = self.run_check("integrations")
        self.assertEqual(code, CRITICAL, out)
        self.assertIn("b (B): setup_error, no route", out)
        self.assertIn("failed=1;;;0;2", out)

    def test_retry_and_not_loaded_are_warnings(self):
        self.mock.entries = [self.entry("a", "setup_retry"), self.entry("b", "not_loaded")]
        code, out = self.run_check("integrations")
        self.assertEqual(code, WARNING, out)
        self.assertIn("2 of 2 integrations not loaded", out)

    def test_disabled_entries_are_ignored(self):
        self.mock.entries = [self.entry("a", "not_loaded", disabled_by="user"), self.entry("b", "loaded")]
        code, out = self.run_check("integrations")
        self.assertEqual(code, OK, out)
        self.assertIn("all 1 integrations", out)

    def test_exclude_by_domain_or_title(self):
        self.mock.entries = [self.entry("dlna_dms", "not_loaded"), self.entry("b", "loaded", title="Router")]
        self.assertEqual(self.run_check("integrations", "-x", "dlna_*")[0], OK)
        self.assertEqual(self.run_check("integrations", "-x", "Dlna*")[0], OK)

    def test_critical_wins_over_warning(self):
        self.mock.entries = [self.entry("a", "not_loaded"), self.entry("b", "migration_error")]
        self.assertEqual(self.run_check("integrations")[0], CRITICAL)


class EntityTests(Base):
    def setUp(self):
        super().setUp()
        self.mock.states = [
            state("sensor.disk_free", "19.0", friendly_name="Disk free", unit_of_measurement="GiB"),
            state("sensor.load", "3.5", friendly_name="Load"),
            state("switch.pump", "on", friendly_name="Pump"),
            state("sensor.gone", "unavailable", friendly_name="Gone"),
            state("sensor.text", "hello", friendly_name="Text"),
        ]

    def test_numeric_with_thresholds(self):
        code, out = self.run_check("entity", "-e", "sensor.disk_free", "-w", "5:", "-c", "2:")
        self.assertEqual(code, OK, out)
        self.assertIn("Disk free is 19 GiB", out)
        self.assertIn("sensor.disk_free=19;5;2", out)  # one-sided ranges are plain numbers in perfdata
        self.assertEqual(self.run_check("entity", "-e", "sensor.disk_free", "-w", "20:", "-c", "2:")[0], WARNING)
        self.assertEqual(self.run_check("entity", "-e", "sensor.disk_free", "-w", "20:", "-c", "19.5:")[0], CRITICAL)
        self.assertEqual(self.run_check("entity", "-e", "sensor.load", "-w", "2", "-c", "4")[0], WARNING)

    def test_expected_state(self):
        self.assertEqual(self.run_check("entity", "-e", "switch.pump", "--expect", "on")[0], OK)
        code, out = self.run_check("entity", "-e", "switch.pump", "--expect", "off", "--expect", "idle")
        self.assertEqual(code, CRITICAL, out)
        self.assertIn("expected off or idle", out)

    def test_unavailable(self):
        self.assertEqual(self.run_check("entity", "-e", "sensor.gone")[0], WARNING)
        self.assertEqual(self.run_check("entity", "-e", "sensor.gone", "--unavailable-critical")[0], CRITICAL)

    def test_unknown_entity_is_unknown(self):
        code, out = self.run_check("entity", "-e", "sensor.nope")
        self.assertEqual(code, UNKNOWN, out)
        self.assertIn("does not exist", out)

    def test_thresholds_on_text_are_unknown(self):
        self.assertEqual(self.run_check("entity", "-e", "sensor.text", "-w", "5")[0], UNKNOWN)

    def test_text_without_thresholds_is_ok(self):
        self.assertEqual(self.run_check("entity", "-e", "sensor.text")[0], OK)

    def test_regex_expect_must_match_the_whole_state(self):
        self.assertEqual(self.run_check("entity", "-e", "sensor.text", "-R", "--expect", "hel+o")[0], OK)
        code, out = self.run_check("entity", "-e", "sensor.text", "-R", "--expect", "hel")
        self.assertEqual(code, CRITICAL, out)
        self.assertEqual(self.run_check("entity", "-e", "sensor.text", "-R", "--expect", "x|hello")[0], OK)

    def test_not_expect(self):
        self.assertEqual(self.run_check("entity", "-e", "switch.pump", "--not-expect", "off")[0], OK)
        code, out = self.run_check("entity", "-e", "switch.pump", "--not-expect", "on")
        self.assertEqual(code, CRITICAL, out)
        self.assertIn("not expected on", out)
        self.assertEqual(self.run_check("entity", "-e", "switch.pump", "-R", "--not-expect", "o.*")[0], CRITICAL)

    def test_expect_and_not_expect_together(self):
        self.assertEqual(self.run_check("entity", "-e", "sensor.text", "-R", "--expect", "h.*",
                                        "--not-expect", "hell.*")[0], CRITICAL)

    def test_invalid_regex_is_unknown(self):
        self.assertEqual(self.run_check("entity", "-e", "sensor.text", "-R", "--expect", "(")[0], UNKNOWN)

    def test_timestamp_epoch_and_iso(self):
        import time as clock
        from datetime import datetime, timedelta, timezone
        now = clock.time()
        self.mock.states += [
            state("sensor.fresh", str(int(now - 5)), friendly_name="Fresh"),
            state("sensor.stale", str(int(now - 500)), friendly_name="Stale"),
            state("sensor.iso", (datetime.now(timezone.utc) - timedelta(seconds=120)).isoformat(),
                  friendly_name="Iso"),
            state("sensor.iso_z", (datetime.now(timezone.utc) - timedelta(seconds=120)).strftime("%Y-%m-%dT%H:%M:%SZ"),
                  friendly_name="IsoZ"),
            state("sensor.iso_local", datetime.now().strftime("%Y-%m-%dT%H:%M:%S"), friendly_name="IsoLocal"),
        ]
        code, out = self.run_check("entity", "-e", "sensor.fresh", "--timestamp", "-w", "20", "-c", "60")
        self.assertEqual(code, OK, out)
        self.assertIn("sensor.fresh_age=", out)
        code, out = self.run_check("entity", "-e", "sensor.stale", "--timestamp", "-w", "20", "-c", "60")
        self.assertEqual(code, CRITICAL, out)
        self.assertEqual(self.run_check("entity", "-e", "sensor.stale", "--timestamp", "-w", "20", "-c", "900")[0],
                         WARNING)
        for name in ("sensor.iso", "sensor.iso_z"):
            code, out = self.run_check("entity", "-e", name, "--timestamp", "-w", "300")
            self.assertEqual(code, OK, out)
            self.assertEqual(self.run_check("entity", "-e", name, "--timestamp", "-c", "60")[0], CRITICAL)
        code, out = self.run_check("entity", "-e", "sensor.iso_local", "--timestamp", "-c", "60")
        self.assertEqual(code, OK, out)

    def test_timestamp_that_is_not_one_is_unknown(self):
        self.assertEqual(self.run_check("entity", "-e", "sensor.text", "--timestamp", "-c", "5")[0], UNKNOWN)

    def test_clock_offset(self):
        from datetime import datetime, timedelta, timezone
        read = datetime.now(timezone.utc).replace(microsecond=0) - timedelta(seconds=10)  # whole seconds, as a local-time clock text has

        def clock(entity_id, offset, local=False, **times):
            moment = read + timedelta(seconds=offset)
            text = moment.astimezone().strftime("%Y-%m-%d %H:%M:%S") if local else moment.isoformat()
            item = state(entity_id, text, friendly_name=entity_id)
            item.update(times or {"last_updated": read.isoformat()})
            return item

        self.mock.states += [
            clock("sensor.rtc_sync", 0.4, local=True),
            clock("sensor.rtc_fast", 90),
            clock("sensor.rtc_slow", -400, local=True),
            # last_reported wins over last_updated
            clock("sensor.rtc_reported", 0, last_updated=(read - timedelta(seconds=3600)).isoformat(),
                  last_reported=read.isoformat()),
            state("sensor.rtc_text", "noon", friendly_name="Text clock", last_updated=read.isoformat()),
        ]
        code, out = self.run_check("entity", "-e", "sensor.rtc_sync", "--clock", "-w", "60", "-c", "300")
        self.assertEqual(code, OK, out)
        self.assertRegex(out, r"in sync \(read 1[01] s ago\)")  # 10 s plus the run time
        self.assertIn("sensor.rtc_sync_offset=", out)
        code, out = self.run_check("entity", "-e", "sensor.rtc_fast", "--clock", "-w", "60", "-c", "300")
        self.assertEqual(code, WARNING, out)
        self.assertIn("90 s fast", out)
        code, out = self.run_check("entity", "-e", "sensor.rtc_slow", "--clock", "-w", "60", "-c", "300")
        self.assertEqual(code, CRITICAL, out)
        self.assertIn("400 s slow", out)
        self.assertEqual(self.run_check("entity", "-e", "sensor.rtc_reported", "--clock", "-c", "5")[0], OK)
        self.assertEqual(self.run_check("entity", "-e", "sensor.rtc_text", "--clock", "-c", "5")[0], UNKNOWN)

    def test_range_like_check_hassio(self):
        self.assertEqual(self.run_check("entity", "-e", "sensor.load", "-c", "3:4")[0], OK)
        self.assertEqual(self.run_check("entity", "-e", "sensor.load", "-c", "4:5")[0], CRITICAL)

    def test_entity_option_is_required(self):
        self.assertEqual(self.run_check("entity")[0], UNKNOWN)


class PsiTests(Base):
    def setUp(self):
        super().setUp()
        self.set_pressure()

    def set_pressure(self, **override):
        self.mock.states = []
        for resource, kinds in (("cpu", ("some",)), ("io", ("some", "full")), ("memory", ("some", "full"))):
            for kind in kinds:
                for seconds in ("10s", "60s", "300s"):
                    key = "%s_%s_%s" % (resource, kind, seconds)
                    self.mock.states.append(state("sensor.system_monitor_%s_pressure_%s_%s_average" % (resource, kind, seconds),
                                                  str(override.get(key, 0.5)), unit_of_measurement="%"))
                self.mock.states.append(state("sensor.system_monitor_%s_pressure_%s_total" % (resource, kind), "123456",
                                              unit_of_measurement="\u03bcs"))

    def test_ok_with_perfdata_like_the_netways_check(self):
        code, out = self.run_check("psi")
        self.assertEqual(code, OK, out)
        self.assertIn("states: ok=5", out)
        perf = out.split(" | ")[1]
        self.assertIn("cpu-some-avg10=0.5%;@30:100;@95:100;0;100", perf)
        self.assertIn("cpu-some-total=123456c;;;0", perf)
        self.assertIn("memory-some-avg300=0.5%;@10:100;@25:100;0;100", perf)
        self.assertIn("memory-full-avg60=0.5%;@5:100;@10:100;0;100", perf)
        self.assertIn("memory-full-avg10=0.5%;@10:100;@25:100;0;100", perf)
        self.assertNotIn("cpu-full", perf)  # the kernel has no full pressure for the CPU
        self.assertEqual(len(perf.split()), 4 + 8 + 8, perf)  # cpu some, io some+full, memory some+full: 3 averages + total each

    def test_thresholds(self):
        self.set_pressure(memory_some_10s=12)
        self.assertEqual(self.run_check("psi")[0], WARNING)
        self.set_pressure(memory_some_10s=30)
        self.assertEqual(self.run_check("psi")[0], CRITICAL)
        self.set_pressure(memory_full_60s=6)  # only the 60s value has the lower limits
        self.assertEqual(self.run_check("psi")[0], WARNING)
        self.set_pressure(memory_full_300s=6)
        self.assertEqual(self.run_check("psi")[0], OK)
        self.set_pressure(io_some_60s=40)
        self.assertEqual(self.run_check("psi")[0], WARNING)
        self.assertEqual(self.run_check("psi", "--warning-io-avg", "@50:100")[0], OK)

    def test_missing_entity_is_unknown(self):
        self.mock.states = self.mock.states[:-1]
        code, out = self.run_check("psi")
        self.assertEqual(code, UNKNOWN, out)
        self.assertIn("enable it", out)


class CommandLineTests(unittest.TestCase):
    def test_usage_error_is_unknown(self):
        result = subprocess.run([sys.executable, "-B", PLUGIN, "health"], capture_output=True, text=True)
        self.assertEqual(result.returncode, UNKNOWN)

    def test_bad_threshold_is_unknown(self):
        result = subprocess.run([sys.executable, "-B", PLUGIN, "updates", "-H", "127.0.0.1", "-w", "abc"],
                                capture_output=True, text=True)
        self.assertEqual(result.returncode, UNKNOWN, result.stdout)

    def test_version(self):
        result = subprocess.run([sys.executable, "-B", PLUGIN, "-V"], capture_output=True, text=True)
        self.assertEqual(result.returncode, 0)
        self.assertIn("check_homeassistant", result.stdout)


if __name__ == "__main__":
    unittest.main()
