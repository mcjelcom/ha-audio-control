"""Every description_placeholders key a step passes must be rendered somewhere.

`async_step_user` computed `suggested_ports` (the list of discovered serial ports
plus `demo`) and passed it as a placeholder, but its description string never
interpolated it -- so the hint was dead on the very step where the user picks a
port, and `demo` was undiscoverable unless they read the docs.

An unrendered placeholder is silent: HA does not warn, the form renders fine, and
the only symptom is a missing hint nobody knows to expect. The reverse -- a
description referencing a placeholder that is NOT supplied -- is louder but still
only shows as a literal `{suggested_ports}` in the UI. Both directions are
checked here.

strings.json and translations/en.json must also agree; en.json is what HA
actually serves, so a fix applied to only one of them would not reach users.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest

from custom_components.audio_control.config_flow import DEMO_LABEL, _port_selector

COMPONENT = Path("custom_components/audio_control")
STRINGS = COMPONENT / "strings.json"
EN = COMPONENT / "translations" / "en.json"

# Placeholders each step supplies, read off the async_show_form calls in
# config_flow.py. Kept explicit rather than parsed so that adding a placeholder
# without a matching string is caught here.
SUPPLIED: dict[str, set[str]] = {
    "user": {"error_detail"},
    "reconfigure": {"error_detail"},
}


def load(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text())
    return data


def placeholders_in(text: str) -> set[str]:
    """Placeholder names referenced by a description string."""
    return set(re.findall(r"\{([a-z_]+)\}", text))


@pytest.mark.parametrize("path", [STRINGS, EN], ids=["strings.json", "en.json"])
@pytest.mark.parametrize("step", sorted(SUPPLIED))
def test_supplied_placeholders_are_rendered(path: Path, step: str) -> None:
    """A computed placeholder that no string uses is dead code with a cost.

    The work to gather it still happens -- _list_serial_ports() runs in the
    executor on every form render -- while the user sees nothing.
    """
    config = load(path)["config"]
    used = placeholders_in(config["step"][step].get("description", ""))
    # error_detail is shown by the error message, not by the page text.
    used |= placeholders_in(config["error"]["cannot_connect"])
    expected = SUPPLIED[step]
    missing = expected - used
    assert not missing, f"{path.name} step '{step}' never renders: {sorted(missing)}"


@pytest.mark.parametrize("path", [STRINGS, EN], ids=["strings.json", "en.json"])
@pytest.mark.parametrize("step", sorted(SUPPLIED))
def test_referenced_placeholders_are_supplied(path: Path, step: str) -> None:
    """A description must not reference a placeholder the flow never passes.

    That renders as a literal "{foo}" in the UI.
    """
    desc = load(path)["config"]["step"][step].get("description", "")
    unknown = placeholders_in(desc) - SUPPLIED[step]
    assert not unknown, (
        f"{path.name} step '{step}' references unsupplied: {sorted(unknown)}"
    )


def test_strings_and_en_translation_agree() -> None:
    """en.json is what HA serves; strings.json is the source of truth.

    A divergence means a fix landed in one file only, so users still see the old
    text. Compared structurally rather than byte-wise to tolerate key ordering.
    """
    assert load(STRINGS) == load(EN), (
        "strings.json and translations/en.json have diverged"
    )


def test_demo_is_offered_where_the_port_is_chosen() -> None:
    """Someone without the hardware must be able to find demo mode."""
    options = _port_selector(["/dev/ttyUSB0"]).config["options"]
    assert {"value": DEMO_LABEL, "label": DEMO_LABEL} in options
    assert "demo" in DEMO_LABEL.lower()


def test_every_error_key_used_by_the_flow_has_a_string() -> None:
    """A missing error string renders as the raw key in the UI.

    invalid_regex was added with its handler; this guards the next one.
    """
    source = (COMPONENT / "config_flow.py").read_text()
    setup, _, options = source.partition("class AudioControlOptionsFlow")
    # Shared by both flows.
    both = {"input_name_not_unique"}
    for section, flow_src in (("config", setup), ("options", options)):
        used = set(re.findall(r'errors\[[^]]+\]\s*=\s*"([a-z_]+)"', flow_src)) | both
        assert len(used) > 2, f"no error keys found for {section}"
        for path in (STRINGS, EN):
            defined = set(load(path)[section].get("error", {}))
            missing = used - defined
            assert not missing, f"{path.name} {section}: {sorted(missing)}"
