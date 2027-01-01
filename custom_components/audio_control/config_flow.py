"""Config flow for Audio Control."""

from __future__ import annotations

import glob
import logging
import re
from typing import TYPE_CHECKING, Any

from homeassistant import config_entries
from homeassistant.config_entries import ConfigFlowResult
from homeassistant.const import CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector

from ._schema import vol

try:
    # HA 2025.x moved this to helpers.service_info.usb; older releases and the
    # re-export both live under components.usb. Prefer the new location.
    from homeassistant.helpers.service_info.usb import UsbServiceInfo
except ImportError:  # pragma: no cover - depends on HA version
    from homeassistant.components.usb import (  # type: ignore[attr-defined]
        UsbServiceInfo,
    )

from .const import (
    CONF_BAUD_RATE,
    CONF_DEVICE_PROFILE,
    CONF_LOGIN_PASSWORD,
    CONF_LOGIN_USERNAME,
    CONF_NUM_SOURCES,
    CONF_NUM_ZONES,
    CONF_SOURCE_NAMES,
    CONF_STREAMERS,
    CONF_ZONE_NAMES,
    DEMO_PORT,
    DOMAIN,
)
from .profile_loader import load_all_profiles
from .streamer_link import input_name_is_unique

if TYPE_CHECKING:
    from collections.abc import Mapping

_LOGGER = logging.getLogger(__name__)

CUSTOM_DEVICE_OPTION = ">> Custom Device (define via UI)"  # stored/API value
CUSTOM_DEVICE_LABEL = "My device isn't listed (set it up by hand)"
DEMO_LABEL = "Demo (no hardware needed)"

# Choices offered by the custom-device wizard. The options form labels fields
# zone_1..zone_N / source_1..source_N from static translations (strings.json),
# which cover 1..32 (LABELLED_MAX): raising a maximum here needs labels added there too
# (tests/audio_control/test_options_flow_labels.py checks it).
CUSTOM_ZONE_CHOICES = [2, 4, 6, 8, 12, 16]
CUSTOM_SOURCE_CHOICES = [2, 4, 6, 8]
LABELLED_MAX = 32


def _resolve_sources(profile: dict[str, Any]) -> tuple[int, dict[int, str]]:
    """Return (count, names) from a profile's `sources`, which may be int or dict.

    Profiles express sources either as a plain count (`sources: 6`) or as a
    mapping (`sources: {count: 2, names: {1: BUS, 2: LINE}}`). The engine already
    handles both, but the config flow did raw arithmetic on the value -- so the
    five profiles using the mapping form (Marantz, Monoprice 31028, NAD, Rotel
    RA-1572, Yamaha) raised TypeError on Submit and could never be added.
    """
    raw = profile.get("sources", 6)
    if isinstance(raw, int):
        return raw, {}
    if isinstance(raw, dict):
        names = {int(k): str(v) for k, v in (raw.get("names") or {}).items()}
        # A names mapping without an explicit count implies one source per name.
        count = raw.get("count") or len(names) or 6
        return int(count), names
    return 6, {}


def _typed_port(text: str) -> str:
    """The port for what the Connection field holds."""
    text = text.strip()
    return DEMO_PORT if text in (DEMO_LABEL, DEMO_PORT.title()) else text


def _shown_port(port: str) -> str:
    """The inverse: what the Connection field shows for a port."""
    return DEMO_LABEL if port == DEMO_PORT else port


def _port_selector(ports: list[str]) -> selector.SelectSelector:
    """A dropdown of detected ports that also accepts a typed network address."""
    options = [selector.SelectOptionDict(value=p, label=p) for p in ports]
    # A list that accepts typed text shows an option's value, not its label.
    options.append(selector.SelectOptionDict(value=DEMO_LABEL, label=DEMO_LABEL))
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options,
            custom_value=True,
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    )


_PASSWORD = selector.TextSelector(
    selector.TextSelectorConfig(type=selector.TextSelectorType.PASSWORD)
)


def _names_from_input(
    user_input: dict[str, Any], kind: str, current: dict[int, str]
) -> dict[int, str]:
    """Names typed for `zone_N` / `source_N`; a cleared field keeps its old name."""
    return {
        i: str(user_input.get(f"{kind}_{i}") or "").strip() or name
        for i, name in current.items()
    }


def _names_schema(kind: str, names: dict[int, str]) -> dict[Any, Any]:
    return {vol.Optional(f"{kind}_{i}", default=name): str for i, name in names.items()}


def _duplicate_input_errors(names: dict[int, str]) -> dict[str, str]:
    """Inputs are selected by NAME, so two with one name pick the wrong one."""
    return {
        f"source_{i}": "input_name_not_unique"
        for i in names
        if not input_name_is_unique(i, names, len(names))
    }


def _is_network_url(port: str) -> bool:
    """Check if port is a network URL (rfc2217:// is recognised to refuse it)."""
    return port.startswith(("socket://", "rfc2217://"))


def _list_serial_ports() -> list[str]:
    """Discover available serial ports."""
    import serial.tools.list_ports

    ports = []
    for port_info in serial.tools.list_ports.comports():
        ports.append(port_info.device)
    for pattern in [
        "/dev/ttyUSB*",
        "/dev/ttyACM*",
        "/dev/ttyAMA*",
        "/dev/serial/by-id/*",
    ]:
        ports.extend(glob.glob(pattern))
    return sorted(set(ports))


def _test_port(port: str) -> str | None:
    """Test a port (serial or network). Returns None on success, error on failure."""
    if port == DEMO_PORT:
        return None

    if _is_network_url(port):
        return _test_network_port(port)
    return _test_serial_port(port)


def _test_serial_port(port: str) -> str | None:
    """Test a local serial port."""
    import serial

    try:
        s = serial.Serial(port, timeout=1)
        s.close()
        return None
    except PermissionError:
        return f"Permission denied for {port}. Add user to 'dialout' group."
    except (serial.SerialException, OSError) as err:
        return str(err)


def _test_network_port(port: str) -> str | None:
    """Test a network URL (socket://host:port) by attempting TCP connect."""
    import socket
    import urllib.parse

    if port.startswith("rfc2217://"):
        # The async serial library needs a real socket, which pyserial's RFC 2217
        # client does not offer: it would pass this test and never connect.
        return "rfc2217:// isn't supported. Use socket://host:port"
    try:
        parsed = urllib.parse.urlparse(port)
        hostname = parsed.hostname
        net_port = parsed.port
        if not hostname or not net_port:
            return f"Invalid URL format: {port}. Use socket://host:port"
        sock = socket.create_connection((hostname, net_port), timeout=3)
        sock.close()
        return None
    except TimeoutError:
        return f"Connection timed out to {port}"
    except OSError as err:
        return f"Cannot connect to {port}: {err}"


class AudioControlConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle config flow for Audio Control."""

    VERSION = 3

    def __init__(self) -> None:
        """Initialize flow with storage for multi-step custom device wizard."""
        self._custom_data: dict[str, Any] = {}
        self._discovered_port: str | None = None
        # Everything but the names, held while the names page is open.
        self._new_entry: dict[str, Any] = {}

    async def async_step_usb(self, discovery_info: UsbServiceInfo) -> ConfigFlowResult:
        """Handle a USB-serial adapter discovered via the manifest usb matchers.

        Without this step, plugging in any FTDI/CH340/CP2102/PL2303 adapter --
        the most common USB-serial chips, many unrelated to audio gear -- would
        raise UnknownStep because the manifest registers the integration for USB
        discovery. We pre-fill the port and hand off to the normal user step so
        the person still picks the device profile.
        """
        port = discovery_info.device
        # One config entry per port; do not offer discovery for a port already set.
        await self.async_set_unique_id(f"ac_{port}")
        self._abort_if_unique_id_configured()

        self._discovered_port = port
        # Surface the port in the confirmation form's title.
        self.context["title_placeholders"] = {"port": port}
        return await self.async_step_user()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: Select device profile and serial port."""
        errors: dict[str, str] = {}
        error_detail = ""

        # Load available profiles
        profiles = await self.hass.async_add_executor_job(
            load_all_profiles, self.hass.config.config_dir
        )
        profile_names = sorted(profiles.keys()) + [CUSTOM_DEVICE_OPTION]

        if user_input is not None:
            profile_name = user_input[CONF_DEVICE_PROFILE]
            port = _typed_port(user_input[CONF_PORT])

            # Custom device -> go to multi-step wizard
            if profile_name == CUSTOM_DEVICE_OPTION:
                # Say so now, not after four pages of questions.
                await self.async_set_unique_id(f"ac_{port}", raise_on_progress=False)
                self._abort_if_unique_id_configured()
                self._custom_data["port"] = port
                return await self.async_step_custom_basic()

            profile = profiles.get(profile_name)

            if not profile:
                errors["base"] = "invalid_profile"
            elif port != DEMO_PORT:
                error_msg = await self.hass.async_add_executor_job(_test_port, port)
                if error_msg:
                    errors["base"] = "cannot_connect"
                    error_detail = error_msg

            if not errors and profile:
                # raise_on_progress=False: a waiting USB discovery card for the same
                # adapter must not block someone adding it by hand.
                await self.async_set_unique_id(f"ac_{port}", raise_on_progress=False)
                self._abort_if_unique_id_configured()

                num_zones = profile.get("zones", 6)
                num_sources, profile_source_names = _resolve_sources(profile)
                baud = profile.get("serial", {}).get("baud_rate", 9600)

                # Prefer the profile's own source names (e.g. "HDMI 1",
                # "Optical") over generic "Source N" labels.
                source_names = {
                    i: profile_source_names.get(i, f"Source {i}")
                    for i in range(1, num_sources + 1)
                }
                zone_names = {i: f"Zone {i}" for i in range(1, num_zones + 1)}

                title = profile.get("name", profile_name)
                if port == DEMO_PORT:
                    title += " (Demo)"

                self._new_entry = {
                    "title": title,
                    "data": {
                        "port": port,
                        CONF_DEVICE_PROFILE: profile_name,
                        CONF_BAUD_RATE: baud,
                        CONF_NUM_ZONES: num_zones,
                        CONF_NUM_SOURCES: num_sources,
                    },
                    CONF_SOURCE_NAMES: source_names,
                    CONF_ZONE_NAMES: zone_names,
                }
                return await self.async_step_names()

        # Discover serial ports + allow network URLs
        available_ports = await self.hass.async_add_executor_job(_list_serial_ports)
        # After an error, show what was entered. Otherwise a USB-discovered port
        # takes precedence as the default.
        prev = user_input or {}
        default_port = (
            prev.get(CONF_PORT)
            or self._discovered_port
            or (available_ports[0] if available_ports else DEMO_LABEL)
        )
        default_device = prev.get(CONF_DEVICE_PROFILE, profile_names[0])

        return self.async_show_form(
            step_id="user",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_DEVICE_PROFILE, default=default_device
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(
                                    value=name,
                                    label=CUSTOM_DEVICE_LABEL
                                    if name == CUSTOM_DEVICE_OPTION
                                    else name,
                                )
                                for name in profile_names
                            ],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Required(CONF_PORT, default=default_port): _port_selector(
                        sorted(
                            {*available_ports, default_port} - {DEMO_PORT, DEMO_LABEL}
                        )
                    ),
                }
            ),
            errors=errors,
            description_placeholders={"error_detail": error_detail},
        )

    async def async_step_names(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Last setup step: name the rooms and inputs (defaults are fine)."""
        new = self._new_entry
        zones: dict[int, str] = new[CONF_ZONE_NAMES]
        sources: dict[int, str] = new[CONF_SOURCE_NAMES]
        errors: dict[str, str] = {}
        if user_input is not None:
            zones = _names_from_input(user_input, "zone", zones)
            sources = _names_from_input(user_input, "source", sources)
            errors = _duplicate_input_errors(sources)
            if not errors:
                return self.async_create_entry(
                    title=new["title"],
                    data=new["data"],
                    options={CONF_SOURCE_NAMES: sources, CONF_ZONE_NAMES: zones},
                )
        return self.async_show_form(
            step_id="names",
            data_schema=vol.Schema(
                _names_schema("zone", zones)
                # A CD player has one "input": nothing to tell apart.
                | (_names_schema("source", sources) if len(sources) > 1 else {})
            ),
            errors=errors,
            description_placeholders={"device": new["title"]},
        )

    # --- Custom Device Wizard: Step 1 - Basic Info --------------------------

    async def async_step_custom_basic(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Custom device: basic info (name, zones, sources, baud)."""
        if user_input is not None:
            self._custom_data.update(user_input)
            return await self.async_step_custom_serial()

        return self.async_show_form(
            step_id="custom_basic",
            data_schema=vol.Schema(
                {
                    vol.Required("device_name", default="My Device"): str,
                    vol.Required("zones", default=6): vol.In(CUSTOM_ZONE_CHOICES),
                    vol.Required("sources", default=4): vol.In(CUSTOM_SOURCE_CHOICES),
                    vol.Required("baud_rate", default=9600): vol.In(
                        [4800, 9600, 19200, 38400, 57600, 115200]
                    ),
                }
            ),
        )

    # --- Custom Device Wizard: Step 2 - Serial Framing ----------------------

    async def async_step_custom_serial(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Custom device: serial framing (prefix, suffix, terminator)."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # Without a terminator no reply ever ends, so nothing is ever read.
            if not user_input["response_terminator"]:
                errors["response_terminator"] = "terminator_required"
            for key in ("command_suffix", "response_terminator"):
                try:
                    user_input[key].encode("ascii").decode("unicode_escape")
                except UnicodeError:
                    errors[key] = "invalid_escape"
            if not errors:
                self._custom_data.update(user_input)
                return await self.async_step_custom_commands()

        prev = user_input or {}
        return self.async_show_form(
            step_id="custom_serial",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required(key, default=prev.get(key, default)): str
                    for key, default in (
                        ("command_prefix", ""),
                        ("command_suffix", "\\r"),
                        ("response_prefix", ""),
                        ("response_terminator", "\\r"),
                    )
                }
                | {
                    vol.Required(
                        "command_delay_ms", default=prev.get("command_delay_ms", 100)
                    ): vol.All(vol.Coerce(int), vol.Range(min=50, max=2000)),
                }
            ),
        )

    # --- Custom Device Wizard: Step 3 - Commands ----------------------------

    async def async_step_custom_commands(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Custom device: command templates."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # A cleared optional command means "my device has none".
            commands = {k: v for k, v in user_input.items() if v.strip()}
            for key, template in commands.items():
                try:
                    template.format(zone=1, source=1, volume=1)
                except (LookupError, ValueError, TypeError, AttributeError):
                    errors[key] = "invalid_template"
            if not errors:
                self._custom_data["commands"] = commands
                return await self.async_step_custom_response()

        prev = user_input or {}
        return self.async_show_form(
            step_id="custom_commands",
            errors=errors,
            data_schema=vol.Schema(
                {
                    (
                        vol.Required(key, default=prev.get(key, default))
                        if required
                        # Not a default: that would bring a cleared one back.
                        else vol.Optional(
                            key,
                            description={
                                "suggested_value": prev.get(key, "")
                                if prev
                                else default
                            },
                        )
                    ): str
                    for key, default, required in (
                        ("status", "Z{zone:02d}STA", True),
                        ("power_on", "Z{zone:02d}PON", True),
                        ("power_off", "Z{zone:02d}POFF", True),
                        ("volume_set", "Z{zone:02d}VOL{volume:02d}", True),
                        ("volume_up", "Z{zone:02d}VU", False),
                        ("volume_down", "Z{zone:02d}VD", False),
                        ("mute_on", "Z{zone:02d}MUON", True),
                        ("mute_off", "Z{zone:02d}MUOFF", True),
                        ("source_set", "Z{zone:02d}SRC{source:02d}", True),
                    )
                }
            ),
        )

    # --- Custom Device Wizard: Step 4 - Response Pattern --------------------

    async def async_step_custom_response(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Custom device: response parsing."""
        errors: dict[str, str] = {}
        if user_input is not None:
            # Compile the pattern here, while the user can still see and edit the
            # field. create_engine() compiles it at setup time and sits outside
            # the try/except in async_setup_entry, so a typo'd regex made the
            # entry raise re.error on every load -- and since reconfigure only
            # edits the port, the entry could never be repaired, only deleted.
            try:
                pattern = re.compile(user_input["status_pattern"])
            except re.error:
                errors["status_pattern"] = "invalid_regex"
            else:
                # The wizard only makes multi-zone devices: a reply that doesn't
                # say which zone it is about can't be used.
                if "zone" not in pattern.groupindex:
                    errors["status_pattern"] = "zone_group_required"
            if not errors:
                self._custom_data["response"] = user_input
                return await self._create_custom_entry()

        # On a validation retry, re-show what the user typed rather than the
        # canned defaults -- otherwise a single bad regex silently discards the
        # four other fields they had already filled in.
        prev = user_input or {}
        return self.async_show_form(
            step_id="custom_response",
            errors=errors,
            data_schema=vol.Schema(
                {
                    vol.Required(
                        "status_pattern",
                        default=prev.get(
                            "status_pattern",
                            r"Z(?P<zone>\d{2}) PWR(?P<power>\d)"
                            r" SRC(?P<source>\d{2})"
                            r" VOL(?P<volume>\d{2})"
                            r" MUT(?P<mute>\d)",
                        ),
                    ): str,
                    vol.Required(
                        "volume_min", default=prev.get("volume_min", 0)
                    ): vol.Coerce(int),
                    vol.Required(
                        "volume_max", default=prev.get("volume_max", 38)
                    ): vol.Coerce(int),
                    vol.Required(
                        "volume_inverted", default=prev.get("volume_inverted", False)
                    ): bool,
                    vol.Required(
                        "error_response", default=prev.get("error_response", "?")
                    ): str,
                }
            ),
        )

    # --- Create entry from custom wizard data -------------------------------

    async def _create_custom_entry(self) -> ConfigFlowResult:
        """Build a profile from the wizard data and create the config entry."""
        d = self._custom_data
        port = d["port"]
        device_name = d["device_name"]

        # Validate serial port (unless demo)
        if port != DEMO_PORT:
            error_msg = await self.hass.async_add_executor_job(_test_port, port)
            if error_msg:
                _LOGGER.warning("Serial port error: %s", error_msg)
                # Continue anyway - user chose the port in step 1

        num_zones = d["zones"]
        num_sources = d["sources"]
        baud = d["baud_rate"]

        # Build the inline profile (stored in config entry data)
        custom_profile = {
            "name": device_name,
            "manufacturer": "Custom",
            "models": [device_name],
            "zones": num_zones,
            "sources": num_sources,
            "serial": {
                "baud_rate": baud,
                "data_bits": 8,
                "parity": "none",
                "stop_bits": 1,
                "command_delay_ms": d.get("command_delay_ms", 100),
                "command_prefix": d.get("command_prefix", ""),
                "command_suffix": d.get("command_suffix", "\\r"),
                "response_prefix": d.get("response_prefix", ""),
                "response_terminator": d.get("response_terminator", "\\r"),
            },
            "commands": d.get("commands", {}),
            "response": {
                "status_pattern": d["response"]["status_pattern"],
                "error_response": d["response"]["error_response"],
                "mapping": {
                    "power": {
                        "field": "power",
                        "type": "bool",
                        "on_value": "1",
                        "off_value": "0",
                    },
                    "mute": {
                        "field": "mute",
                        "type": "bool",
                        "on_value": "1",
                        "off_value": "0",
                    },
                    "volume": {
                        "field": "volume",
                        "type": "int",
                        "min": d["response"]["volume_min"],
                        "max": d["response"]["volume_max"],
                        "inverted": d["response"]["volume_inverted"],
                    },
                    "source": {"field": "source", "type": "int"},
                },
            },
            "volume": {
                "min": d["response"]["volume_min"],
                "max": d["response"]["volume_max"],
                "inverted": d["response"]["volume_inverted"],
            },
            "features": {
                "has_tone_controls": False,
                "has_group_mode": False,
                "has_all_off": False,
                "has_balance": False,
                "unsolicited_updates": False,
            },
        }

        source_names = {i: f"Source {i}" for i in range(1, num_sources + 1)}
        zone_names = {i: f"Zone {i}" for i in range(1, num_zones + 1)}

        title = device_name + (" (Demo)" if port == DEMO_PORT else "")

        self._new_entry = {
            "title": title,
            "data": {
                "port": port,
                CONF_DEVICE_PROFILE: "__custom__",
                CONF_BAUD_RATE: baud,
                CONF_NUM_ZONES: num_zones,
                CONF_NUM_SOURCES: num_sources,
                "custom_profile": custom_profile,
            },
            CONF_SOURCE_NAMES: source_names,
            CONF_ZONE_NAMES: zone_names,
        }
        return await self.async_step_names()

    @callback
    def _async_save_and_reload(
        self, entry: config_entries.ConfigEntry, reason: str, **changes: Any
    ) -> ConfigFlowResult:
        """Update the entry and reload it exactly once.

        async_update_reload_and_abort reloads even when our update listener
        already does, so the serial port was opened, closed and opened again.
        """
        # Read first: the listener's reload starts right away and unregisters it.
        reloads_itself = bool(entry.update_listeners)
        changed = self.hass.config_entries.async_update_entry(entry, **changes)
        if not (changed and reloads_itself):
            self.hass.config_entries.async_schedule_reload(entry.entry_id)
        return self.async_abort(reason=reason)

    # --- Reauthentication ---------------------------------------------------

    async def async_step_reauth(
        self,
        entry_data: Mapping[str, Any],  # noqa: ARG002 - HA's required signature
    ) -> ConfigFlowResult:
        """Start reauth after ConfigEntryAuthFailed.

        `entry_data` is the entry's DATA, but our credentials live in options (see
        _apply_credential_override), so it carries nothing useful here and the
        confirm step reads options directly.

        Only the JSON engine authenticates (RTI AD-810 ships admin/admin), so this
        is reached when a device rejects the stored credentials. Before this
        existed, AuthenticationError became ConfigEntryNotReady and HA retried the
        same wrong password indefinitely, without asking anyone to correct it.
        """
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Collect replacement credentials and retry setup."""
        errors: dict[str, str] = {}
        reauth_entry = self._get_reauth_entry()

        if user_input is not None:
            username = user_input.get(CONF_LOGIN_USERNAME, "").strip()
            password = user_input.get(CONF_LOGIN_PASSWORD, "").strip()
            if not username and not password:
                # Submitting the form unchanged would retry the credentials that
                # just failed, looping the user straight back here.
                errors["base"] = "credentials_required"
            else:
                # Credentials live in options (see _apply_credential_override), so
                # seed from the existing dict rather than replacing it --
                # async_update_entry overwrites options wholesale, and the zone and
                # source names live there too.
                options = dict(reauth_entry.options)
                if username:
                    options[CONF_LOGIN_USERNAME] = username
                if password:
                    options[CONF_LOGIN_PASSWORD] = password
                return self._async_save_and_reload(
                    reauth_entry, "reauth_successful", options=options
                )

        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_LOGIN_USERNAME,
                        default=reauth_entry.options.get(CONF_LOGIN_USERNAME, ""),
                    ): str,
                    # Never pre-filled, so the stored secret is not echoed back.
                    vol.Optional(CONF_LOGIN_PASSWORD): _PASSWORD,
                }
            ),
            errors=errors,
            description_placeholders={"device": reauth_entry.title},
        )

    # --- Reconfigure Flow ---------------------------------------------------

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle reconfiguration (change serial port without re-adding)."""
        errors: dict[str, str] = {}
        error_detail = ""

        if user_input is not None:
            new_port = _typed_port(user_input[CONF_PORT])

            if new_port != DEMO_PORT:
                error_msg = await self.hass.async_add_executor_job(_test_port, new_port)
                if error_msg:
                    errors["base"] = "cannot_connect"
                    error_detail = error_msg

            if not errors:
                # The unique_id IS the port (f"ac_{port}") and is the only
                # duplicate guard. Updating data without it left a reconfigured
                # entry still claiming its OLD port, so the same physical port
                # could then be added a second time -- two managers opening one
                # serial link and fighting over it -- while a move onto another
                # entry's port went unchecked in the other direction.
                reconfigure_entry = self._get_reconfigure_entry()
                new_unique_id = f"ac_{new_port}"
                if new_unique_id != reconfigure_entry.unique_id:
                    await self.async_set_unique_id(
                        new_unique_id, raise_on_progress=False
                    )
                    self._abort_if_unique_id_configured()
                return self._async_save_and_reload(
                    reconfigure_entry,
                    "reconfigure_successful",
                    data={**reconfigure_entry.data, "port": new_port},
                    unique_id=new_unique_id,
                )

        # The dropdown also accepts typed text: discovery cannot list network
        # addresses (socket://host:port).
        available_ports = await self.hass.async_add_executor_job(_list_serial_ports)
        current_port = _shown_port(
            (user_input or self._get_reconfigure_entry().data).get(CONF_PORT, DEMO_PORT)
        )

        return self.async_show_form(
            step_id="reconfigure",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_PORT, default=current_port): _port_selector(
                        sorted({*available_ports, current_port} - {DEMO_LABEL})
                    ),
                }
            ),
            errors=errors,
            description_placeholders={"error_detail": error_detail},
        )

    # --- Options Flow -------------------------------------------------------

    @staticmethod
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,  # noqa: ARG004
    ) -> config_entries.OptionsFlow:
        """Create options flow.

        The entry is not passed in: HA sets `config_entry` on the flow itself,
        and assigning it explicitly is deprecated (hard error in 2025.12).
        """
        return AudioControlOptionsFlow()


class AudioControlOptionsFlow(config_entries.OptionsFlow):
    """The Configure button: a menu with one short page per task."""

    # No __init__: assigning self.config_entry is deprecated (HA reports it and
    # it becomes a hard error in 2025.12). The base class already provides it.

    _zone: int = 1  # the room whose streamer is being edited

    def _names(self, option: str, count: str, default: str) -> dict[int, str]:
        """Stored names for every zone/input, with "Zone N"-style fallbacks."""
        stored = self.config_entry.options.get(option) or {}
        names = {int(k): str(v) for k, v in stored.items() if v}
        total = int(self.config_entry.data.get(count, 6))
        return {i: names.get(i, f"{default} {i}") for i in range(1, total + 1)}

    def _zone_names(self) -> dict[int, str]:
        return self._names(CONF_ZONE_NAMES, CONF_NUM_ZONES, "Zone")

    def _source_names(self) -> dict[int, str]:
        return self._names(CONF_SOURCE_NAMES, CONF_NUM_SOURCES, "Source")

    def _save(self, **changes: Any) -> ConfigFlowResult:
        """Store changes on top of the existing options.

        async_create_entry REPLACES the options dict, so a page must never write
        only its own keys: that once dropped the saved device password.
        """
        return self.async_create_entry(
            title="", data={**self.config_entry.options, **changes}
        )

    async def async_step_init(
        self,
        user_input: dict[str, Any] | None = None,  # noqa: ARG002 - HA's signature
    ) -> ConfigFlowResult:
        """Show the menu."""
        menu = ["zones", "streamers"]
        if len(self._source_names()) > 1:
            menu.insert(1, "inputs")
        # Only profiles with a json.login block (RTI ships admin/admin).
        if await self._async_profile_requires_login():
            menu.append("login")
        return self.async_show_menu(step_id="init", menu_options=menu)

    async def async_step_zones(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Rename the rooms."""
        names = self._zone_names()
        if user_input is not None:
            return self._save(
                **{CONF_ZONE_NAMES: _names_from_input(user_input, "zone", names)}
            )
        return self.async_show_form(
            step_id="zones", data_schema=vol.Schema(_names_schema("zone", names))
        )

    async def async_step_inputs(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Rename the inputs."""
        names = self._source_names()
        errors: dict[str, str] = {}
        if user_input is not None:
            names = _names_from_input(user_input, "source", names)
            errors = _duplicate_input_errors(names)
            if not errors:
                return self._save(**{CONF_SOURCE_NAMES: names})
        return self.async_show_form(
            step_id="inputs",
            data_schema=vol.Schema(_names_schema("source", names)),
            errors=errors,
        )

    async def async_step_login(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change the device's username and password."""
        if user_input is not None:
            # Blank means "leave the stored value alone", not "empty password":
            # the form never shows the stored secret.
            return self._save(
                **{
                    key: value
                    for key in (CONF_LOGIN_USERNAME, CONF_LOGIN_PASSWORD)
                    if (value := str(user_input.get(key) or "").strip())
                }
            )
        return self.async_show_form(
            step_id="login",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_LOGIN_USERNAME,
                        default=self.config_entry.options.get(CONF_LOGIN_USERNAME, ""),
                    ): str,
                    vol.Optional(CONF_LOGIN_PASSWORD): _PASSWORD,
                }
            ),
        )

    # --- Linked streamers: pick a room, then edit that one room --------------

    def _links(self) -> dict[str, dict[str, Any]]:
        """Stored links, ignoring malformed ones (the runtime does too)."""
        stored = self.config_entry.options.get(CONF_STREAMERS)
        if not isinstance(stored, dict):
            return {}
        return {str(k): dict(v) for k, v in stored.items() if isinstance(v, dict)}

    def _link_label(self, zone: int, name: str) -> str:
        """What the room picker shows, for example "Kitchen: Chromecast (Streamer)"."""
        link = self._links().get(str(zone))
        if not link or not link.get("entity_id"):
            return f"{name}: no streamer"
        entity_id = str(link["entity_id"])
        state = self.hass.states.get(entity_id)
        streamer = state.name if state else entity_id
        try:
            source = self._source_names().get(int(link.get("source") or 0))
        except (TypeError, ValueError):
            source = None
        return f"{name}: {streamer} ({source})" if source else f"{name}: {streamer}"

    async def async_step_streamers(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick the room to link."""
        names = self._zone_names()
        if user_input is not None:
            self._zone = int(user_input["zone"])
            return await self.async_step_streamer()
        if len(names) == 1:
            return await self.async_step_streamer()
        return self.async_show_form(
            step_id="streamers",
            data_schema=vol.Schema(
                {
                    vol.Required("zone", default=str(self._zone)): (
                        selector.SelectSelector(
                            selector.SelectSelectorConfig(
                                options=[
                                    selector.SelectOptionDict(
                                        value=str(i), label=self._link_label(i, name)
                                    )
                                    for i, name in names.items()
                                ],
                                mode=selector.SelectSelectorMode.LIST,
                            )
                        )
                    )
                }
            ),
        )

    async def async_step_streamer(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Link a streamer (any media player) to the chosen room, or unlink it."""
        inputs = self._source_names()
        links = self._links()
        errors: dict[str, str] = {}
        if user_input is not None:
            entity_id = user_input.get("streamer")
            source = user_input.get("streamer_input")
            entry = er.async_get(self.hass).async_get(entity_id) if entity_id else None
            if not entity_id:
                links.pop(str(self._zone), None)
            elif entry is not None and entry.platform == DOMAIN:
                # A zone fed by a zone would switch itself in a loop.
                errors["streamer"] = "streamer_is_zone"
            elif not source:
                errors["streamer_input"] = "input_required"
            elif not input_name_is_unique(int(source), inputs, len(inputs)):
                errors["streamer_input"] = "input_name_not_unique"
            else:
                links[str(self._zone)] = {
                    "entity_id": entity_id,
                    "source": int(source),
                    "auto_off_minutes": int(user_input.get("auto_off") or 0),
                }
            if not errors:
                return self._save(**{CONF_STREAMERS: links})
            shown = user_input  # re-show what was typed, not what is stored
        else:
            link = links.get(str(self._zone), {})
            shown = {
                "streamer": link.get("entity_id"),
                "streamer_input": str(link["source"]) if link.get("source") else None,
                "auto_off": link.get("auto_off_minutes") or 0,
            }

        def suggest(key: str) -> dict[str, Any]:
            return {"suggested_value": shown.get(key)}

        return self.async_show_form(
            step_id="streamer",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        "streamer", description=suggest("streamer")
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(domain="media_player")
                    ),
                    vol.Optional(
                        "streamer_input", description=suggest("streamer_input")
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=[
                                selector.SelectOptionDict(value=str(i), label=name)
                                for i, name in inputs.items()
                            ],
                            mode=selector.SelectSelectorMode.DROPDOWN,
                        )
                    ),
                    vol.Optional(
                        "auto_off", description=suggest("auto_off")
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=0,
                            max=240,
                            step=1,
                            unit_of_measurement="min",
                            mode=selector.NumberSelectorMode.BOX,
                        )
                    ),
                }
            ),
            errors=errors,
            description_placeholders={
                "zone": self._zone_names().get(self._zone, f"Zone {self._zone}")
            },
        )

    async def _async_profile_requires_login(self) -> bool:
        """Whether this entry's profile declares a json.login block.

        Profile loading reads YAML from disk, so it goes through the executor.
        """
        profile_name = self.config_entry.data.get(CONF_DEVICE_PROFILE, "")
        if profile_name == "__custom__":
            profile = self.config_entry.data.get("custom_profile") or {}
        else:
            profiles = await self.hass.async_add_executor_job(
                load_all_profiles, self.hass.config.config_dir
            )
            profile = profiles.get(profile_name) or {}
        json_cfg = profile.get("json")
        return isinstance(json_cfg, dict) and bool(json_cfg.get("login"))
