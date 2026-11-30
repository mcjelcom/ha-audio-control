# Names and settings

You set everything up with clicks. There are no files to edit.

![Configure and Reconfigure](assets/diagrams/names-settings.svg)

## Rename zones and sources

At first, the zones are called *Zone 1, Zone 2…* and the sources *Source 1,
Source 2…*. To give them real names:

1. Go to **Settings → Devices & services → Audio Control**.
2. Click the **gear icon** (Configure) next to your amplifier.
3. Type the new names, such as *Kitchen*, *Patio*, *TV*, and *Streamer*, and click
   **Submit**.

![Renaming zones and sources](assets/screenshots/options-names.png){ width="420" }

The new names appear on the zones and in each zone's source list.

!!! note "Amplifier with a password?"
    A few amplifiers, such as RTI, need a username and password. Enter them on the
    same screen. To keep the stored ones, leave the boxes empty.

## Link a streamer to a zone

If a streamer, such as a Chromecast or an AirPlay speaker, is wired into one of your
amplifier's inputs, link it to the zone. Then the zone turns on and picks that input
when the streamer starts playing. Requires Audio Control 2.1 or later.

1. Rename the input the streamer is wired to, for example *Streamer*. Each linked input
   needs a name that no other input has.
2. Go to **Settings → Devices & services → Audio Control → Configure**.
3. Turn on **Set up linked streamers**, then click **Submit**.
4. For each zone, choose:

    | Setting | What it does |
    |---|---|
    | **Streamer** | The media player wired into this zone's amplifier input |
    | **Input it's wired to** | The amplifier input the streamer's cable goes into |
    | **Turn off after stopped** | Minutes after the music stops before the zone turns off; **0** keeps it on |

5. Click **Submit**.

What happens next:

- **The streamer starts playing:** after 3 seconds the zone turns on and selects the
  streamer's input. The wait means a doorbell chime or an announcement doesn't take over
  the zone, and Home Assistant's own announcements never do.
- **You turn the zone off or pick another input while music plays:** the zone stays the
  way you set it, until the streamer stops and starts again.
- **Turn off after stopped:** only after a real stop. A streamer that loses its
  connection never turns the zone off.

Each linked zone also gets a combined player, for example **Kitchen player**. It
plays, pauses, and skips on the streamer, and sets power and volume on the zone, so
Music Assistant, voice assistants, and dashboards see one speaker. Put it in the same
area as the room, under **Settings → Devices & services → Devices**.

!!! note "Amplifiers without power control"
    Some amplifiers (for example the AMC XIA) are switched on at the front panel. The
    link still selects the input, but the combined player shows as off.

## Change the connection

If you moved the adapter to another USB port, or you're switching from `demo` to the
real amplifier, you don't need to start over:

1. Go to **Settings → Devices & services → Audio Control**.
2. Click **⋮** next to your amplifier → **Reconfigure**.
3. Enter the new **Connection** and click **Submit**.

Your zones, names, dashboards, and automations stay as they were.

## Connection types

| You have | Enter in **Connection** |
|---|---|
| USB adapter on the Home Assistant machine | `/dev/serial/by-id/usb-...` ([how to find it](getting-started/install-audio-control.md#finding-the-connection)) |
| Amplifier or adapter on the network | `socket://192.168.1.50:4999` (its address and port) — see [Network connections](reference/network-transport.md) |
| Nothing yet; you're trying it out | `demo` |
