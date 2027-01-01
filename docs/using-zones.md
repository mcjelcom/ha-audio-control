# Using your zones

Each zone of your amplifier is its own **player** in Home Assistant, like a smart
speaker. Use it on dashboards, in the Home Assistant phone app, with voice
assistants, and in automations.

## Your amplifier's page

Go to **Settings → Devices & services → Audio Control →** your amplifier.

![The amplifier's device page](assets/screenshots/device-page.png)

- **Controls**: every zone, with a power button.
- **Diagnostic → Connection**: shows **Connected** while the amplifier answers. If it's
  switched off or the cable is loose, it changes to *Disconnected* after about 3
  minutes: see [Help and troubleshooting](troubleshooting.md).

## Control a zone

Click a zone to open its controls: power, volume, mute, and source.

![A zone's controls](assets/screenshots/zone-more-info.png){ width="420" }

## Put zones on a dashboard

On the device page, click **Add to dashboard** under *Controls*. Or edit any dashboard
and add a **Media control** or **Tile** card for each zone.

![Zones on a dashboard](assets/screenshots/dashboard.png)

## Good to know

![Changes in Home Assistant and on the keypad stay in sync](assets/diagrams/using-zones.svg)

- **Changes made on the amplifier**, from its keypads, remote, or front panel, also show
  up in Home Assistant within a minute.
- **Volume** uses Home Assistant's normal 0–100 % slider, whatever scale your amplifier
  uses internally.
- **Bass, treble, "all zones off" and group mode** are in
  [Automations and extra controls](services.md).
