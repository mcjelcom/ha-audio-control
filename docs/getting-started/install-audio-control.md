# 3. Install Audio Control

![Installing and adding Audio Control](../assets/diagrams/install-audio-control.svg)

## Install it from the Marketplace

The **Marketplace** is Home Assistant's built-in store for community projects. It needs
no setup and no extra account.

1. Go to **Settings → Marketplace**. The first time, read the warning and accept it.
2. Search for **Audio Control** and open it.
3. Click **Install**, then **Install** again to confirm.
4. If Home Assistant asks for a restart, go to **Settings → System → Repairs** and
   restart it from there.

To jump straight there, click this button:

[![Open in the Marketplace](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=mcjelcom&repository=ha-audio-control&category=integration)

!!! note "No Marketplace in your settings?"
    It arrived in Home Assistant 2026.11. Update Home Assistant, or
    [use HACS on older versions](install-hacs.md).

!!! info "Is this safe?"
    Nobody at Home Assistant reviews community projects, so it shows a warning for all of
    them. Audio Control never connects to the internet. It talks only to your amplifier.

## Add your amplifier

If the setup form is already open, skip to step 3.

1. Go to **Settings**, then **Devices & services**.

    ![The Settings menu](../assets/screenshots/settings-menu.png){ width="560" }

2. Click **Add integration** (bottom right). Type **Audio Control** and click it.

    ![Searching for Audio Control](../assets/screenshots/add-integration-search.png){ width="420" }

3. Fill in the form:

    ![The setup form](../assets/screenshots/setup-step1-x86i.png){ width="420" }

    - **Device**: choose your amplifier's model from the list.
    - **Connection**: the USB adapter. Home Assistant usually lists it under
      *Detected locally*. It looks like `/dev/serial/by-id/usb-FTDI_...`. See
      [Finding the connection](#finding-the-connection).

4. Click **Submit**.

Each zone now appears in Home Assistant. Next, give the zones proper names: see
[Names and settings](../configuration.md).

!!! tip "Try it without the amplifier"
    Type **`demo`** in **Connection** to get a pretend amplifier. Everything works the
    same, so you can set up your dashboard first. Later,
    [change the connection](../configuration.md#change-the-connection) to the real one.

## Finding the connection

Go to **Settings → Connectivity → Serial**. It lists the USB adapters that Home
Assistant detects. Copy the one that starts with **`/dev/serial/by-id/`**.

![Settings → Connectivity](../assets/screenshots/connectivity.png){ width="560" }

*(Older Home Assistant versions: **Settings → System → Hardware → ⋮ → All hardware**,
then search for "serial".)*

Nothing listed? See [The adapter isn't listed](../troubleshooting.md#the-adapter-isnt-listed).

## Updates

When a new version comes out, it appears with your other updates in **Settings**. Click
**Update**, then restart Home Assistant.
