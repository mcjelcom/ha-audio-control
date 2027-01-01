# Names and settings

You set everything up with clicks. There are no files to edit.

![Configure and Reconfigure](assets/diagrams/names-settings.svg)

The **gear icon** (Configure) next to your amplifier opens a menu:

![The Configure menu](assets/screenshots/configure-menu.png){ width="420" }

| Choose | To |
|---|---|
| **Room names** | Rename the zones |
| **Input names** | Rename the sources |
| **Linked streamers** | Turn a room on when its Chromecast or AirPlay speaker plays |
| **Device login** | Change the username and password (RTI only) |

To find it, go to **Settings → Devices & services → Audio Control**.

## Rename zones and sources

You can name everything while you add the amplifier. To change a name later:

1. Click the **gear icon**, then **Room names** or **Input names**.
2. Type the new names, such as *Kitchen* and *Patio*, or *TV* and *Streamer*.
3. Click **Submit**.

![Renaming the rooms](assets/screenshots/options-names.png){ width="420" }

The new names appear on the zones and in each zone's source list. Each input needs its
own name.

## Link a streamer to a zone

If a streamer, such as a Chromecast or an AirPlay speaker, is wired into one of your
amplifier's inputs, link it to the zone. Then the zone turns on and picks that input
when the streamer starts playing.

1. Click the **gear icon**, then **Linked streamers**.
2. Choose the room, then click **Submit**. The list shows what each room is linked to.
3. Fill in the form:

    ![Linking a streamer to a room](assets/screenshots/linked-streamer.png){ width="420" }

    | Setting | What it does |
    |---|---|
    | **Streamer** | The media player wired into the amplifier |
    | **Plugged into input** | The amplifier input its cable goes into |
    | **Turn the room off after playback stops** | Minutes to wait; **0** leaves the room on |

4. Click **Submit**. Repeat for the next room.

To unlink a room, clear **Streamer** and click **Submit**.

What happens next:

- **The streamer starts playing:** after 3 seconds the zone turns on and selects the
  streamer's input. The wait means a doorbell chime or an announcement doesn't take over
  the zone, and Home Assistant's own announcements never do.
- **You turn the zone off or pick another input while music plays:** the zone stays the
  way you set it, until the streamer stops and starts again.
- **Turning the room off:** only after a real stop. A streamer that loses its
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
3. Pick the new **Connection** and click **Submit**.

Your zones, names, dashboards, and automations stay as they were.

## Connection types

| You have | Enter in **Connection** |
|---|---|
| USB adapter on the Home Assistant machine | `/dev/serial/by-id/usb-...` ([how to find it](getting-started/install-audio-control.md#finding-the-connection)) |
| Amplifier or adapter on the network | `socket://192.168.1.50:4999` (its address and port) — see [Network connections](reference/network-transport.md) |
| Nothing yet; you're trying it out | **Demo (no hardware needed)** |
