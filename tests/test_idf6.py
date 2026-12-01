import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from tests import _util  # noqa: F401
import fwidf
import idf6

# The lines a real 6.1.1 build printed (hive-fw #79).
MQTT_6_1 = ("CMake Error at /opt/esp-idf/tools/cmake/build.cmake:268 (message):\n"
            "  Failed to resolve component 'mqtt' required by component 'main': unknown name.\n")
DP83848_6_1 = ("main/eth.c:41:28: error: implicit declaration of function "
               "'esp_eth_phy_new_dp83848'; did you mean 'esp_eth_phy_new_generic'? "
               "[-Wimplicit-function-declaration]\n")


def tree(files: dict) -> Path:
    d = Path(tempfile.mkdtemp())
    for rel, text in files.items():
        f = d / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(text)
    return d


class Hints(unittest.TestCase):
    def test_the_6_1_errors_get_the_registry_fix(self):
        self.assertEqual(len(idf6.hints(MQTT_6_1)), 1)
        self.assertIn("espressif/mqtt", idf6.hints(MQTT_6_1)[0])
        got = idf6.hints(DP83848_6_1)
        self.assertEqual(len(got), 1)
        self.assertIn("espressif/dp83848", got[0])
        self.assertIn("esp_eth_phy_new_generic", got[0])
        self.assertEqual(len(idf6.hints(MQTT_6_1 + DP83848_6_1)), 2)

    def test_other_errors_get_none(self):
        self.assertEqual(idf6.hints("main/app.c:3:10: fatal error: foo.h: No such file or directory"), [])
        self.assertEqual(idf6.hints(""), [])


class SourceFindings(unittest.TestCase):
    def test_mqtt_without_its_dependency(self):
        src = tree({"main/app.c": "#include <stdio.h>\n#include \"mqtt_client.h\"\n"})
        got = idf6.source_findings(src, 6)
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0].startswith("main/app.c:2: "), got[0])
        self.assertIn("espressif/mqtt", got[0])
        self.assertEqual(idf6.source_findings(src, 5), [])

    def test_declared_dependency_is_quiet(self):
        src = tree({"main/app.c": "#include \"mqtt_client.h\"\n",
                    "main/idf_component.yml": "dependencies:\n  espressif/mqtt: \"*\"\n"})
        self.assertEqual(idf6.source_findings(src, 6), [])

    def test_requires_and_phy_call(self):
        src = tree({"main/CMakeLists.txt": "idf_component_register(SRCS app.c REQUIRES esp_eth mqtt)\n",
                    "main/eth.c": "phy = esp_eth_phy_new_dp83848(&phy_config);\n"})
        got = idf6.source_findings(src, 6)
        self.assertEqual(len(got), 2)
        self.assertIn("espressif/dp83848", got[1])

    def test_priv_requires_mqtt(self):
        src = tree({"main/CMakeLists.txt": "idf_component_register(SRCS app.c PRIV_REQUIRES mqtt)\n"})
        got = idf6.source_findings(src, 6)
        self.assertEqual(len(got), 1)
        self.assertIn("espressif/mqtt", got[0])

    def test_every_phy_that_left_idf6(self):
        for call, registry in [("ip101", "ip101"), ("lan87xx", "lan87xx"), ("lan8720", "lan87xx"),
                               ("rtl8201", "rtl8201"), ("ksz80xx", "ksz80xx"),
                               ("ksz8041", "ksz80xx"), ("ksz8081", "ksz80xx")]:
            src = tree({"main/eth.c": f"phy = esp_eth_phy_new_{call}(&phy_config);\n"})
            got = idf6.source_findings(src, 6)
            self.assertEqual(len(got), 1, call)
            self.assertIn(f"espressif/{registry}", got[0])
            declared = tree({"main/eth.c": f"phy = esp_eth_phy_new_{call}(&phy_config);\n",
                             "main/idf_component.yml": f"dependencies:\n  espressif/{registry}: \"*\"\n"})
            self.assertEqual(idf6.source_findings(declared, 6), [], call)
            err = f"main/eth.c:9:11: error: implicit declaration of function 'esp_eth_phy_new_{call}'"
            (hint,) = idf6.hints(err)
            self.assertIn(f"espressif/{registry}", hint)

    def test_generic_phy_is_quiet(self):
        src = tree({"main/eth.c": "phy = esp_eth_phy_new_generic(&phy_config);\n"})
        self.assertEqual(idf6.source_findings(src, 6), [])

    def test_build_trees_and_fetched_components_are_skipped(self):
        src = tree({"build/x.c": "#include \"mqtt_client.h\"\n",
                    "build-qemu/x.c": "#include \"mqtt_client.h\"\n",
                    "managed_components/espressif__mqtt/mqtt_client.c": "#include \"mqtt_client.h\"\n",
                    "main/app.c": "int main(void) { return 0; }\n"})
        self.assertEqual(idf6.source_findings(src, 6), [])


class BuildOutput(unittest.TestCase):
    def test_newest_run_only(self):
        b = tree({"log/idf_py_stderr_output_100": "old err\n",
                  "log/idf_py_stdout_output_100": "old out\n",
                  "log/idf_py_stderr_output_200": MQTT_6_1,
                  "log/idf_py_stdout_output_200": "new out\n"})
        t = time.time()
        for n in ("100", "200"):
            for k in ("stderr", "stdout"):
                f = b / f"log/idf_py_{k}_output_{n}"
                os.utime(f, (t - 100 if n == "100" else t, t - 100 if n == "100" else t))
        got = idf6.build_output(b)
        self.assertIn("Failed to resolve component 'mqtt'", got)
        self.assertIn("new out", got)
        self.assertNotIn("old", got)

    def test_a_log_older_than_the_build_is_not_read(self):
        b = tree({"log/idf_py_stderr_output_100": MQTT_6_1})
        f = b / "log/idf_py_stderr_output_100"
        os.utime(f, (time.time() - 100,) * 2)
        self.assertEqual(idf6.build_output(b, time.time() - 10), "")
        self.assertEqual(idf6.build_output(Path(tempfile.mkdtemp())), "")


class FwBuild(unittest.TestCase):
    def test_a_failed_6_1_build_prints_the_hint(self):
        src = tree({"main/app.c": "#include \"mqtt_client.h\"\n"})
        pins = {"idf": "v6.1.1", "target": "esp32"}

        def fake_build(env, s, p, qemu, rest):
            (s / "build/log").mkdir(parents=True, exist_ok=True)
            (s / "build/log/idf_py_stderr_output_4242").write_text(MQTT_6_1)
            return 1

        with mock.patch.object(fwidf, "need_env", return_value=({}, pins)), \
                mock.patch.object(fwidf, "prepare", return_value=src), \
                mock.patch.object(fwidf, "build_tree", side_effect=fake_build), \
                mock.patch("builtins.print") as out:
            self.assertEqual(fwidf.cmd_build([str(src)]), 1)
        lines = [c.args[0] for c in out.call_args_list]
        self.assertTrue(any(l.startswith("fw: IDF v6.1.1: main/app.c:1: ") for l in lines), lines)
        hint = [l for l in lines if l.startswith("fw: hint: ")]
        self.assertEqual(len(hint), 1, lines)
        self.assertIn("espressif/mqtt", hint[0])

    def test_a_passing_build_prints_no_hint(self):
        src = tree({"main/app.c": "int x;\n"})
        with mock.patch.object(fwidf, "need_env", return_value=({}, {"idf": "v6.1.1", "target": "esp32"})), \
                mock.patch.object(fwidf, "prepare", return_value=src), \
                mock.patch.object(fwidf, "build_tree", return_value=0), \
                mock.patch("builtins.print") as out:
            self.assertEqual(fwidf.cmd_build([str(src)]), 0)
        self.assertEqual(out.call_args_list, [])


if __name__ == "__main__":
    unittest.main()
