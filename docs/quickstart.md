# Quickstart

Set up Audio Control in four steps, each linked to a detailed guide.

!!! abstract "You'll need"
    - Your amplifier, such as an **AMC X86i**
    - A **Raspberry Pi 4 or 5** (a Pi 3 also works) with its official power supply
    - A **USB-to-RS232 adapter** and a **serial cable** (DB9)
    - About **1 hour**

![The four steps](assets/diagrams/quickstart-steps.svg)

## Step 1 — Connect the hardware

Plug the USB adapter into the Raspberry Pi, and the serial cable into the amplifier's
**RS232** port.

[What to buy →](getting-started/prerequisites.md)

## Step 2 — Install Home Assistant

Install **Home Assistant OS** on the Raspberry Pi and open it in your browser.

[Install Home Assistant →](getting-started/install-home-assistant.md)

*To manage the Pi remotely instead, see
[Choose how to install](getting-started/choose-install.md).*

## Step 3 — Install Audio Control

Go to **Settings → Marketplace**, search for **Audio Control**, and click **Install**.

[Install Audio Control →](getting-started/install-audio-control.md)

## Step 4 — Add your amplifier

1. Go to **Settings → Devices & services → Add integration**.
2. Search for **Audio Control** and click it.

    ![Searching for Audio Control](assets/screenshots/add-integration-search.png){ width="420" }

3. In **Device**, choose your amplifier. In **Connection**, pick its port.

    ![Choosing the amplifier](assets/screenshots/setup-step1-x86i.png){ width="420" }

4. Click **Submit**, name your rooms and inputs, and click **Submit** again.

Each zone now appears, ready to switch on, turn up, and change source.

![Your zones on a dashboard](assets/screenshots/dashboard.png)

!!! tip "No amplifier connected yet?"
    In **Connection**, pick **Demo (no hardware needed)** to try a pretend amplifier.

**Next:** [link your streamers](configuration.md#link-a-streamer-to-a-zone), or see the
full [AMC X86i example](examples/amc-x86i.md).
