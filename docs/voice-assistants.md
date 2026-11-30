# Voice control and AI assistants

Home Assistant has its own voice assistant, **Assist**. Talk to it in the Home Assistant
phone app or on a voice speaker such as the Home Assistant Voice Preview Edition. Add an
AI model such as Google Gemini, and it also understands everyday phrasing and picks
inputs for you.

To use Alexa or Google Assistant instead, see
[Apple Home, Google Home, and Alexa](smart-home.md).

## What each assistant can do

| You say | Assist (built in) | Assist with an AI model |
|---|:---:|:---:|
| "Turn on Kitchen" | ✅ | ✅ |
| "Set Kitchen volume to 30 percent" | ✅ | ✅ |
| "Mute Kitchen" | ✅ | ✅ |
| "Is the Bedroom on?" | ✅ | ✅ |
| "Switch Kitchen to the CD input" | ❌ | ✅ |

The built-in Assist runs on your Home Assistant, free and private. An AI model sends what
you say to its provider, such as Google. For how we tested, see
[Compatibility](compatibility.md).

## Step 1: Give your zones names you can say

Assist matches a zone by its **full name**, which starts with the amplifier's name (for
example *AMC X86 Zone 1*). Give each zone a short name to say:

1. Go to **Settings → Devices & services → Entities** and click a zone.
2. Click the **settings** icon, then **Voice assistants**.
3. Under **Aliases**, add a name such as *Kitchen*, and click **Update**.

Or put each zone in an area (*Kitchen*), and say "Turn on the music in the kitchen."

## Step 2: Choose what Assist can control

Go to **Settings → Voice assistants → Expose**. Make sure your zones are switched on.

!!! warning "Expose only what voice should control"
    An AI model can act on anything you expose. Don't expose switches that would cause
    harm if turned off by mistake, such as the power plug of the computer running Home
    Assistant.

## Step 3: Add an AI model (optional)

These steps use **Google Gemini**. OpenAI, Anthropic, and Ollama (which runs on your own
computer) work the same way.

1. Create an API key in [Google AI Studio](https://aistudio.google.com/apikey).
2. In Home Assistant, go to **Settings → Devices & services → Add integration**, search
   for **Google Gemini**, and paste the key.
3. On the integration's page, click the **settings** icon on **Google AI Conversation**.
4. Under **Control Home Assistant**, choose **Assist**, then click **Submit**.

!!! warning "Without step 4, Gemini can't control anything"
    It only chats. It answers "I don't know which device that is" for every zone.

!!! note "Free plan limits"
    Google's free plan limits how many requests you can make each day. Google may also use
    what you say to improve its products. See
    [Google's terms](https://ai.google.dev/gemini-api/terms).

## Step 4: Set up the assistant

1. Go to **Settings → Voice assistants → Add assistant**.
2. Fill in the settings:

    | Setting | Choose |
    |---|---|
    | **Conversation agent** | **Google AI Conversation** (or **Home Assistant** without AI) |
    | **Prefer handling commands locally** | On |
    | **Speech-to-text** | **Google AI STT**, or **Home Assistant Cloud** |
    | **Text-to-speech** | **Google Translate**, or **Home Assistant Cloud** |

3. Click **Create**. Then click the assistant's **⋮** menu and choose
   **Set as preferred**.

With **Prefer handling commands locally** on, simple commands such as "Turn on Kitchen"
run on your Home Assistant, without the AI. Only the rest goes to the AI model.

## Step 5: Talk to your zones

- **Phone:** in the Home Assistant app, tap the **Assist** icon (top right), then the
  microphone.
- **Dashboard:** click the **Assist** icon at the top of any dashboard and type or speak.
- **Voice speaker:** say its wake word, then the command.

Try these:

- "Turn on Kitchen."
- "Switch Kitchen to the CD input." (AI model)
- "Set Kitchen volume to 25 percent."
- "What is Kitchen playing from?" (AI model)
- "Turn off Kitchen."

## Play music by voice

With [Music Assistant](music-assistant.md), Assist can find and play music: "Play
*artist* on Kitchen player." Music Assistant searches your music services and starts the
song. The combined player turns the zone on with the right input first. To set it up, see
[Link a streamer to a zone](configuration.md#link-a-streamer-to-a-zone).

We haven't tested playing music by voice yet.

## Troubleshooting

| Problem | What to check |
|---|---|
| "I can't find a device named …" | The zone has an alias (step 1) and is exposed (step 2) |
| The AI model chats but doesn't act | **Control Home Assistant** is set to **Assist** (step 3) |
| "Service unavailable" or a quota error | The free plan is busy or used up; try again later, or choose another model |
