"""What ESP-IDF 6 moved out of the IDF, and the fix fw names for it.

IDF 6 moved parts of the IDF into Espressif's component registry. A target
built on 5.x that uses one fails on 6.x with a CMake or compile error whose
own HINT is generic (the mqtt one says "the component may have moved").
`fw build` calls this twice:

  - before the build, when fw.json pins IDF 6 or later: `source_findings`
    reads the sources for what moved (an include, a call, a REQUIRES) and
    the project's idf_component.yml files for the registry dependency;
  - after a failed build: `hints` reads the build's output (idf.py's
    build/log/idf_py_std*_output_* files) and names the fix for each
    error it knows.

mqtt and dp83848 were seen on a real 6.1.1 build (hive-fw #79: an MQTT
target and an Ethernet target's QEMU build). The other PHY drivers moved
with DP83848 to espressif/esp-eth-drivers, one registry component each
(ip101, lan87xx, rtl8201, ksz80xx); their entries follow DP83848's, with
the IDF 5 constructor names, alias macros included. Add one from a log.
"""
from __future__ import annotations

import re
from pathlib import Path

# name: the IDF 5 component; registry: its registry name; source: what in
# the sources shows a target uses it; error: what the 6.x build says; fix.
MOVED = [
    {
        "name": "mqtt",
        "registry": "espressif/mqtt",
        "source": re.compile(r'#\s*include\s*[<"]mqtt_client\.h[>"]|\b(?:PRIV_)?REQUIRES\b[^)]*\bmqtt\b'),
        "error": re.compile(r"Failed to resolve component 'mqtt'|mqtt_client\.h: No such file"),
        "fix": "the MQTT client left ESP-IDF 6 for the component registry: add "
               "`espressif/mqtt: \"*\"` under dependencies in main/idf_component.yml "
               "(or idf.py add-dependency \"espressif/mqtt\"); nothing else changes",
    },
    {
        "name": "dp83848",
        "registry": "espressif/dp83848",
        "source": re.compile(r"\besp_eth_phy_new_dp83848\s*\("),
        "error": re.compile(r"esp_eth_phy_new_dp83848"),
        "fix": "the DP83848 PHY driver left ESP-IDF 6: a board with that PHY adds "
               "`espressif/dp83848: \"*\"` to main/idf_component.yml; a QEMU-only "
               "build calls esp_eth_phy_new_generic(&phy_config) instead (QEMU's "
               "open_eth needs no real PHY; its bring-up takes about 0.5 s longer)",
    },
]

# The rest of IDF 5's PHY drivers, which left with DP83848: (component, the
# chip it names, its IDF 5 constructors - an alias macro counts).
_PHYS = [
    ("ip101", "IP101", ("ip101",)),
    ("lan87xx", "LAN87xx", ("lan87xx", "lan8720")),
    ("rtl8201", "RTL8201", ("rtl8201",)),
    ("ksz80xx", "KSZ80xx", ("ksz80xx", "ksz8041", "ksz8081")),
]
for _name, _chip, _calls in _PHYS:
    _call = r"\besp_eth_phy_new_(?:" + "|".join(_calls) + ")"
    MOVED.append({
        "name": _name,
        "registry": f"espressif/{_name}",
        "source": re.compile(_call + r"\s*\("),
        "error": re.compile(_call + r"\b"),
        "fix": f"the {_chip} PHY driver left ESP-IDF 6: a board with that PHY adds "
               f"`espressif/{_name}: \"*\"` to main/idf_component.yml (its "
               f"constructor is esp_eth_phy_new_{_name}); a QEMU-only build calls "
               "esp_eth_phy_new_generic(&phy_config) instead",
    })

SOURCES = ("*.c", "*.h", "*.cpp", "*.hpp", "CMakeLists.txt")
SKIP = {"build", "managed_components", ".git"}


def _files(src: Path):
    for pat in SOURCES:
        yield from _files_named(src, pat)


def _declared(src: Path) -> str:
    """Every idf_component.yml in the project, as one text."""
    return "\n".join(f.read_text(encoding="utf-8", errors="replace")
                     for f in _files_named(src, "idf_component.yml"))


def _files_named(src: Path, name: str):
    """Files matching NAME under SRC, outside build trees and fetched components."""
    for f in src.rglob(name):
        rel = f.relative_to(src).parts
        if not any(p in SKIP or p.startswith("build-") for p in rel[:-1]):
            yield f


def source_findings(src: Path, major: int) -> list[str]:
    """"where: fix" lines for each moved part the sources use without its
    registry dependency, on IDF `major` 6 or later; none below 6."""
    if major < 6:
        return []
    declared = _declared(src)
    out = []
    for m in MOVED:
        if m["registry"] in declared:
            continue
        for f in sorted(_files(src)):
            text = f.read_text(encoding="utf-8", errors="replace")
            hit = m["source"].search(text)
            if hit:
                line = text.count("\n", 0, hit.start()) + 1
                out.append(f"{f.relative_to(src)}:{line}: {m['fix']}")
                break
    return out


def hints(text: str) -> list[str]:
    """The fix for each moved part the build output's errors name."""
    return [m["fix"] for m in MOVED if m["error"].search(text)]


def build_output(build: Path, since: float = 0.0) -> str:
    """The newest idf.py run's output under BUILD/log (its stderr and stdout
    files share a pid suffix), written at or after `since` (a time.time(), so
    an older run's log is never read as this one's), or "" when there is none."""
    logs = sorted((f for f in build.glob("log/idf_py_std*_output_*") if f.stat().st_mtime >= since),
                  key=lambda f: f.stat().st_mtime)
    if not logs:
        return ""
    pid = logs[-1].name.rsplit("_", 1)[-1]
    return "\n".join(f.read_text(encoding="utf-8", errors="replace")
                     for f in logs if f.name.endswith("_" + pid))
