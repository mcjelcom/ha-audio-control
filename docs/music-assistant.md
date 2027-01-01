# Music Assistant

[Music Assistant](https://www.music-assistant.io/) plays Spotify, YouTube Music, radio,
and your own music files on the speakers in your home. With Audio Control, it plays
through your amplifier's zones.

## How it fits together

Your amplifier's zones switch inputs and set the volume, but they can't play a stream
themselves. The music comes from a **streamer** that's wired into one of the
amplifier's inputs.

| Part | What it does | Examples |
|---|---|---|
| Music Assistant | Finds and plays the music | Spotify, YouTube Music, radio |
| Streamer | Turns the stream into sound | Chromecast, AirPlay speaker, Sonos, Echo |
| Cable | Carries the sound to the amplifier | Streamer's audio out → amplifier input 3 |
| Audio Control zone | Turns the room on, picks the input, sets the volume | *Kitchen* on input 3 |

So "play in the kitchen" means two things: Music Assistant plays on the streamer, and
the *Kitchen* zone turns on with the streamer's input selected. Step 6 links the two, so
that happens on its own.

## What you need

- **Home Assistant** with Audio Control. We tested Music Assistant with Home Assistant
  2026.10.
- **A streamer for each input you want to use.** Music Assistant supports Chromecast,
  AirPlay, Sonos, DLNA, Squeezelite, Snapcast, and more. See
  [Music Assistant's player list](https://www.music-assistant.io/player-support/).
- **An audio cable** from the streamer to a free input on your amplifier.
- **A music service account**, if you want one. Check
  [Music Assistant's music provider list](https://www.music-assistant.io/music-providers/)
  for what each service needs (for example, a paid Spotify plan).
- **Memory:** Music Assistant used about 200 MB on a Raspberry Pi 4. Use a Pi with at
  least 2 GB of memory. A Raspberry Pi 3 (1 GB) runs it, but it fills the memory and
  uses about 250 MB of swap, so keep it for testing.

!!! note "Amazon Music"
    Music Assistant doesn't play Amazon Music. Play it from the Amazon Music app on an
    Echo or a Chromecast that's wired into your amplifier. The automation in step 6
    still turns the zone on.

## Step 1: Install Music Assistant

Choose the section for how you installed Home Assistant. If you're not sure, see
[Choose how to install](getting-started/choose-install.md).

### Home Assistant OS

1. Go to **Settings → Apps → app store** (bottom right).
2. Search for **Music Assistant**, click it, and click **Install**.

    If it isn't listed, click **⋮** (top right) → **Repositories**, add
    `https://github.com/music-assistant/home-assistant-addon`, and search again.

3. Turn on **Show in sidebar**, then click **Start**.

Home Assistant finds Music Assistant on its own. Continue with
[step 2](#step-2-connect-home-assistant-to-music-assistant).

### Home Assistant Container (Docker)

1. On the computer that runs Home Assistant, run:

    ```bash
    docker run -d --name music-assistant --network host --restart unless-stopped \
      -v music-assistant:/data ghcr.io/music-assistant/server:latest
    ```

2. **Within 15 minutes**, open `http://<your computer's IP address>:8095` and create
   the admin account.

!!! warning "Create the admin account right away"
    Until the first account exists, anyone on your network who opens that page can
    create it. After 15 minutes the page closes; restart Music Assistant to try again.

### balena

The [balena template](getting-started/install-balena.md) doesn't include Music Assistant
yet. To run it on balena now, follow the Container steps above as an extra service in
your own `docker-compose.yml`.

## Step 2: Connect Home Assistant to Music Assistant

On **Home Assistant OS**, go to **Settings → Devices & services**. Under **Discovered**,
click **Configure** on **Music Assistant**, then click **Submit**. You're done; go to
[step 3](#step-3-sign-in-and-add-your-music).

On **Container** or **balena**:

1. Go to **Settings → Devices & services → Add integration** and search for
   **Music Assistant**.
2. Enter the server's address, for example `http://192.168.1.20:8095`.

    !!! tip "Use the IP address, not 127.0.0.1"
        Home Assistant opens Music Assistant's sign-in page in your browser. Your
        browser must reach that address, so `127.0.0.1` or `localhost` won't work.

3. Sign in with your Music Assistant account. Your browser returns to Home Assistant,
   and the integration is added.

If the browser doesn't return to Home Assistant, add the integration again from a
browser that can open **my.home-assistant.io**. Or create a long-lived access token in
Music Assistant's settings and paste it when Home Assistant asks for one.

## Step 3: Sign in and add your music

1. Open Music Assistant from the sidebar (Home Assistant OS) or at port 8095.
2. Go to **Settings → Providers → Add provider**.
3. Add your music services, such as **Spotify**, **YouTube Music**, or
   **Radio Browser** (free internet radio). Follow each one's sign-in steps.

## Step 4: Check your streamers

Music Assistant finds most streamers on your network by itself. They appear under
**Settings → Players**, and in Home Assistant as media players.

If a streamer is missing, add its provider (for example **AirPlay** or **Sonos**) under
**Settings → Providers**. The amplifier's zones aren't listed there, because they can't
play a stream.

## Step 5: Spotify Connect (optional)

To pick a streamer from inside the Spotify app:

1. In Music Assistant, go to **Settings → Providers → Add provider → Spotify Connect**.
2. Choose the streamer and save.
3. In the Spotify app, tap the **devices** icon. The streamer is in the list.

## Step 6: Link each streamer to its zone

In Audio Control, click **Configure → Linked streamers** and link each streamer to the
room and input it's wired to. See [Link a streamer to a zone](configuration.md#link-a-streamer-to-a-zone).

The zone then turns on and picks the streamer's input when the music starts. Each
linked zone also gets a combined player, such as **Kitchen player**, that Music
Assistant and voice assistants can use as one speaker.

??? note "Audio Control 2.0: use an automation instead"
    Before 2.1, an automation does the switching. Go to **Settings → Automations and
    scenes → Create automation → Edit in YAML**, paste this, and change the names to
    yours:

    ```yaml
    alias: Kitchen streamer on -> Kitchen zone
    triggers:
      - trigger: state
        entity_id: media_player.kitchen_streamer   # your streamer
        to: playing
    actions:
      - action: media_player.turn_on
        target:
          entity_id: media_player.kitchen          # your zone
      - action: media_player.select_source
        target:
          entity_id: media_player.kitchen          # your zone
        data:
          source: Streamer                         # the zone's input name for the streamer
    mode: single
    ```

## Step 7: Play music

- **In Music Assistant**, choose a song, album, playlist, or station, then choose the
  streamer or its combined player (for example **Kitchen player**).
- **From Spotify**, pick the streamer with Spotify Connect (step 5).
- **By voice**, say "Play *artist* on *streamer*." See
  [Voice control and AI assistants](voice-assistants.md).
- **Volume:** use the zone's volume, not the streamer's. Set the streamer to a fixed,
  high-but-clean level once.

## Troubleshooting

| Problem | What to check |
|---|---|
| No sound | The zone is on, on the streamer's input, and not muted |
| The zone doesn't turn on | The streamer is [linked to the zone](configuration.md#link-a-streamer-to-a-zone), and plays for more than 3 seconds |
| A streamer is missing | Its provider is added (step 4), and it's on the same network |
| "Setup was not completed within 15 minutes" | Restart Music Assistant and create the account right away |
| Home Assistant can't sign in | You used the IP address, not `127.0.0.1` (step 2) |
