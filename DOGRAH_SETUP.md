# Connecting a Dograh agent

Dograh does all the talking: the script, answering questions from the knowledge base, interruptions and resuming,
and the voice (Sarvam speech-to-text and text-to-speech). OctaveBroadcast shows your face and moves the mouth from
the audio Dograh plays.

The script, knowledge base and pause-answer-resume method are described in the doc
"Avatar Knowledge Base & Script-Resume Setup". OctaveBroadcast now builds that setup for you.

## 0. Build the agent from the script (recommended)

In OctaveBroadcast: **Plays & links** → your play → **Script & knowledge base**.

1. Enter who the avatar speaks as, the languages, and optionally the greeting and closing line. Keep "AI avatar" in
   the greeting.
2. Paste the script. Start each section with a `#` heading and a `Summary:` line. Either mark segments `[1.1]`,
   `[1.2]`… yourself or just write paragraphs: the app splits them into segments of 2–4 sentences.
3. Paste the FAQ (facts, `Q:`/`A:` pairs with an optional `Covered in: Section N`, and `DO NOT ANSWER` topics with a
   `Say:` line). "Insert template" fills in the format.
4. The **Check** panel shows every section and segment with its length, and lists what to fix: segments that are
   too long or start with "And", digits that should be written as words, missing summaries, answers over 50 words,
   unknown `{{…}}` variables, a greeting without "AI".
5. **Create agent in Dograh** (needs `DOGRAH_API_KEY` on the server) creates the whole agent: the Q&A rules as the
   Global node, one node per section (the first is the Start node with the greeting), a closing node and End Call,
   interruptions turned on, a `last_segment` variable on every section, and the results webhook below already
   filled in. Dograh then checks the workflow and any problems are shown. After editing the script, click
   **Update agent** to send the changes.

Without an API key, download the workflow JSON or copy the prompts from **Prompts to paste by hand**.

Then continue with steps 1 and 4 below (widget and voice). Step 3 (webhook) is already done if the app created the
agent. Make script changes in OctaveBroadcast, not in Dograh's builder, because **Update agent** replaces the nodes.

**Long FAQs:** "In the prompt" puts the FAQ into the Global node, which is simplest and fast for a few pages. For
long material, upload `faq.txt` (download it from the Script page) and any reference PDF in Dograh → Files, choose
"Dograh documents" and paste the document IDs; every section node gets them attached.

**Interruptions from noise:** if coughs or "hmm" stop the avatar too often, raise the minimum words needed to
interrupt in the agent's settings in Dograh (turn start strategy "min words").

## 1. Configure the website widget in Dograh

In the Dograh agent: **Configure Widget**

1. Enable embedding.
2. **Allowed Domains**: add your app's domain, for example `avatar.yourdomain.com`.
3. **Widget Type**: Voice.
4. **Embed mode**: Headless (Bring Your Own UI). OctaveBroadcast provides the buttons and the avatar.
5. Save, copy the whole generated embed code (the `<!-- Dograh Widget -->` block with its `<script>` lines).

**Self-hosted Dograh:** the embed code must load the widget from Dograh's public address, for example
`https://voice.yourdomain.com/embed/dograh-widget.js?...`. If it shows `http://localhost:3010/...`, set
`UI_APP_URL` in Dograh's environment to its public https address, restart Dograh and copy the code again (or replace
`http://localhost:3010` with that address in the pasted code). OctaveBroadcast refuses localhost widget addresses
because viewers' devices can't reach them.

In OctaveBroadcast: **Plays & links** → your play → paste the code into **Dograh embed code** → Save.

## 2. Use the viewer details in your prompts

Each link can carry a viewer ID, name and source. They reach Dograh as context:

| In Dograh prompts | Comes from |
|---|---|
| `{{initial_context.name}}` | `name=` in the link |
| `{{initial_context.viewer_id}}` | `v=` in the link |
| `{{initial_context.source}}` | `src=` in the link |
| `{{initial_context.play}}` | the play's slug |
| `{{initial_context.ob_run}}` | OctaveBroadcast's run ID (used to match the webhook) |

Example greeting: "Namaste {{initial_context.name}}, welcome to ..."

Don't use these values for anything the agent must trust: visitors can edit links. For trusted data, use Dograh's
Pre-Call Data Fetch with the viewer ID.

## 3. Send results back (webhook)

Skip this if OctaveBroadcast created the agent: the webhook node is included. Otherwise add a **Webhook** node to the agent that posts to:

```
https://avatar.yourdomain.com/api/webhooks/dograh?token=<DOGRAH_WEBHOOK_TOKEN>
```

with this JSON body (add any `gathered_context` fields you collect):

```json
{
  "ob_run": "{{initial_context.ob_run}}",
  "call_id": "{{workflow_run_id}}",
  "viewer_id": "{{initial_context.viewer_id}}",
  "disposition": "{{gathered_context.call_disposition}}",
  "duration": "{{cost_info.call_duration_seconds}}",
  "recording_url": "{{recording_url}}",
  "transcript_url": "{{transcript_url}}"
}
```

The Dashboard then shows the outcome, duration, transcript and recording for each conversation.

## 4. Voice

- Set Sarvam as the transcriber and the voice in Dograh's model settings.
- The avatar page in OctaveBroadcast offers a 15-second voice sample cut from your video, for cloning your voice.
- Sarvam's cloned voices use its separate Instant Voice Cloning API. If Dograh's Sarvam voice settings don't accept
  your cloned voice ID, use an ElevenLabs clone in Dograh for now, or add a small adapter in a self-hosted Dograh.

## Audio for the avatar

The talk page loads `audio-tap.js` before the Dograh widget. It notices the agent's incoming WebRTC audio and lets the
renderer read it without changing it. If the widget ever plays audio from inside a cross-origin iframe, the page
can't read it and the mouth won't move; the browser console then shows no `[avatar]` audio. Tell the developer if this
happens; the fallback is moving the lip-sync to the server.

## Different people or clients

Each person gets their own workspace in OctaveBroadcast, and inside it their own avatar (from their video) and plays.
On the Dograh side, give each person their own agent: their script, knowledge base and cloned voice. Paste that agent's
embed code into the plays in their workspace.

One webhook URL serves every workspace. Each conversation carries `ob_run`, so results always land in the right
workspace's dashboard; you don't need a separate token per client.

## Showing the avatar on other websites

In the play's settings, list the websites allowed to show it (for example `https://www.octave-consultancy.com`),
then copy the embed code from **Show the avatar on your websites** into those pages. The frame loads from your
OctaveBroadcast domain, so Dograh's Allowed Domains only needs your OctaveBroadcast domain. Other websites are
blocked from framing the avatar.

## Test order

1. `https://avatar.yourdomain.com/t/<slug>?test=1`: play an audio file and check the lip-sync on a phone and a PC.
2. `https://avatar.yourdomain.com/t/<slug>`: tap Start and talk to the agent; interrupt it with a question.
3. Dashboard: check the run appears, then that the webhook fills in the outcome.
