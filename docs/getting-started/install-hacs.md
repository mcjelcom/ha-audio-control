# Install with HACS (Home Assistant 2026.10 and older)

!!! tip "On Home Assistant 2026.11 or later, skip this page"
    HACS is now built in as the **Marketplace**. See
    [Install Audio Control](install-audio-control.md). If you used HACS before, everything
    you installed with it stays installed and keeps getting updates.

**HACS** is a free "app store" for things the Home Assistant community makes, including
Audio Control. It needs a free [GitHub account](https://github.com/signup).

## Install HACS

Follow the illustrated [HACS installation guide](https://hacs.xyz/docs/use/).

In short:

![Installing HACS and linking GitHub](../assets/diagrams/install-hacs.svg)

1. **Download HACS** into Home Assistant as the guide describes for
   *Home Assistant OS*. (Home Assistant calls extras like this **Apps**, under
   **Settings → Apps**. Older versions called them *add-ons*.)
2. **Restart** Home Assistant: **Settings → System → ⏻ (top right) → Restart Home Assistant**.
3. Go to **Settings → Devices & services → Add integration**. Search for **HACS** and
   tick the boxes.
4. HACS shows a short **code**. Open [github.com/login/device](https://github.com/login/device),
   type the code, and click **Authorize**.

**HACS** now appears in the Home Assistant sidebar.

## Download Audio Control

1. Click **HACS** in the Home Assistant sidebar.
2. Search for **Audio Control** and open it.
3. Click **Download**, then **Download** again to confirm.
4. **Restart** Home Assistant: **Settings → System → ⏻ (top right) → Restart Home Assistant**.

---

**Next:** [Add your amplifier](install-audio-control.md#add-your-amplifier)
