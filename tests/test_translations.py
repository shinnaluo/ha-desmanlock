"""Guard the two translation files and the service definitions.

Chinese users only ever see ``translations/zh-Hans.json``; a key that exists in
``strings.json`` but not there shows up as a raw key in the UI, and vice versa a
leftover key hides a rename. ``Validate`` checks the same thing, these tests make
it runnable locally before pushing.
"""

from __future__ import annotations

import json
import pathlib
import re

COMPONENT = pathlib.Path(__file__).resolve().parent.parent / "custom_components" / "desmanlock"


def load(name: str) -> dict:
    """Load one JSON file from the integration directory."""
    return json.loads((COMPONENT / name).read_text(encoding="utf-8"))


def flatten(node, prefix: str = "") -> set[str]:
    """Return every leaf path of a nested translation tree."""
    out: set[str] = set()
    if isinstance(node, dict):
        for key, value in node.items():
            out |= flatten(value, f"{prefix}/{key}")
    return out


def placeholders(node, prefix: str = "") -> dict[str, list[str]]:
    """Return the ``{placeholder}`` names used by every message."""
    out: dict[str, list[str]] = {}
    if isinstance(node, dict):
        for key, value in node.items():
            path = f"{prefix}/{key}"
            if isinstance(value, dict) and isinstance(value.get("message"), str):
                out[path] = sorted(re.findall(r"\{(\w+)\}", value["message"]))
            else:
                out |= placeholders(value, path)
    return out


def test_strings_and_chinese_translation_have_the_same_keys():
    source = flatten(load("strings.json"))
    translated = flatten(load("translations/zh-Hans.json"))

    assert sorted(translated - source) == []
    assert sorted(source - translated) == []


def test_exception_placeholders_match_between_languages():
    source = placeholders(load("strings.json").get("exceptions", {}))
    translated = placeholders(load("translations/zh-Hans.json").get("exceptions", {}))

    assert translated == source


def test_every_platform_ships_a_translation_section():
    strings = load("strings.json")

    for platform in ("sensor", "binary_sensor", "button", "event", "image"):
        assert strings["entity"][platform], f"strings.json has no entity.{platform} entries"


def test_config_and_options_sections_exist():
    strings = load("strings.json")

    assert strings["config"]["step"]["user"]
    assert strings["config"]["step"]["lock"]
    assert strings["config"]["step"]["reauth_confirm"]
    assert strings["options"]["step"]["init"]


def test_services_are_documented_in_yaml_and_translations():
    strings = load("strings.json")
    translated = load("translations/zh-Hans.json")
    services_yaml = (COMPONENT / "services.yaml").read_text(encoding="utf-8")
    documented = set(re.findall(r"^(\w+):$", services_yaml, re.M))

    assert set(strings["services"]) == documented
    assert set(translated["services"]) == documented
    for name in documented:
        assert strings["services"][name]["fields"], f"service {name} has no documented fields"
        assert set(strings["services"][name]["fields"]) == set(translated["services"][name]["fields"])
