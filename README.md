<div align="center">

<img src="assets/ultron-banner.png" alt="Open Ultron: the glowing red neural orb next to the word ULTRON" width="820">

# Open Ultron

### Your own voice AI assistant, running on your PC, for $0.

Say **"Ultron"**. Ask anything. Get a spoken answer in under a second.<br>
Free cloud models when they're faster, a local model when you're offline, and your data stays on your machine.<br>
**It knows your voice:** Ultron answers only you. Not the TV, not a video, not a guest, not its own voice.

[![Stars](https://img.shields.io/github/stars/codeWithNitish01/OpenUltron?style=social)](https://github.com/codeWithNitish01/OpenUltron/stargazers)
[![License](https://img.shields.io/badge/license-Apache%202.0-green)](LICENSE)
[![Python](https://img.shields.io/badge/python-3.11%E2%80%933.13-blue)](pyproject.toml)
[![Local-first](https://img.shields.io/badge/local--first-127.0.0.1%20only-red)](#privacy-and-security)
[![Built on OpenJarvis](https://img.shields.io/badge/built%20on-OpenJarvis%20(Stanford)-8c1515)](https://github.com/open-jarvis/OpenJarvis)

[Quick start](#1-install) · [Free API keys](#3-free-nvidia-nemotron-api-key) · [Local LLM](#2-local-llm-ollama) · [Privacy](#privacy-and-security) · [Credits](#credits-openjarvis) · [Support](#support-ultron)

<img src="assets/ultron-demo.gif" alt="The Ultron neural orb moving through its states: idle, wake word, listening, thinking (easy, normal, hard), using a tool, speaking, done and error" width="560">

</div>

> **Standing on the shoulders of giants.** Open Ultron is built on **[OpenJarvis](https://github.com/open-jarvis/OpenJarvis)**, the local-first personal AI framework by **Jon Saad-Falcon, Avanika Narayan and the team at Stanford's [Hazy Research](https://hazyresearch.stanford.edu/) and [Scaling Intelligence Lab](https://scalingintelligence.stanford.edu/)** ([paper](https://arxiv.org/abs/2605.17172) · [project site](https://openjarvis.stanford.edu/)). All of the agent, memory, skills and eval machinery is theirs. Ultron adds the voice assistant on top. Please go star **[their repo](https://github.com/open-jarvis/OpenJarvis)** too. Full credits [below](#credits-openjarvis).

---

## Why Ultron?

Most "personal" assistants send every word you say to someone else's server and charge you monthly for it. Ultron flips that:

| | Typical cloud assistant | **Open Ultron** |
|---|---|---|
| Cost | Subscription | **Free** (NVIDIA + OpenRouter free tiers, or 100% local) |
| Wake word + speech-to-text | In the cloud | **On your CPU, offline** |
| Works offline | No | **Yes**, falls back to Ollama automatically |
| Screen reading | Uploads screenshots | **Local vision model**, screenshots never leave |
| Your name / identity | Sent to the model | **Kept on your PC**, swapped in after the reply |
| Who it obeys | Anyone in the room, even a YouTube video saying the wake word | **Only your voice** (voiceprint learned on your PC, never uploaded) |
| Risky actions (send email, shutdown) | Often just happen | **Held until you say "yes"** |
| Open source | No | **Apache 2.0** |

## Features

- 🔐 **Voice ID: it only listens to you.** On first start Ultron asks you to read three short sentences and learns your voice. After that it ignores every other voice: the TV, a video, a guest, a voice note someone plays, and its own speakers. Nobody can take over your assistant by talking to it. The voiceprint is a small file in `~/.openjarvis`, made by a local model, and never leaves your PC. Say "learn my voice" to redo it, or "forget my voice" to turn it off (both are also in Settings → Your voice).
- 🎙️ **Hands-free voice.** Offline "Ultron" wake word + faster-whisper speech-to-text, a deep metallic voice (Edge neural TTS, or fully offline SAPI).
- 🔴 **Floating orb + holographic HUD.** An always-on-top neural orb on your desktop, and a full-screen sci-fi HUD with live transcript at `/ultron`.
- 🧠 **A neural orb that shows its work.** The HUD's core is a live WebGL2 dust cloud: it ripples as you talk, folds tighter the harder Ultron thinks, spins two rings while a tool runs and pulses as it speaks. Open `/ultron?orbdemo` to tour every state; Settings → Core switches back to the classic sphere.
- 🤖 **Two looks: the orb OR a humanoid.** Prefer a face to a sphere? Switch to the **humanoid**, a full-screen Sentinel hologram that listens, thinks and speaks with the same states. Say *"Ultron, humanoid mode"* (or *"back to the orb"*), or pick it in Settings → Look. Your choice is remembered.

  <img src="assets/ultron-looks.png" alt="The Ultron HUD side by side: the red neural orb on the left, the humanoid Sentinel hologram on the right" width="820">
- 🎯 **Pilot mode: Ultron drives your PC.** Say *"pilot mode"* (or press **PILOT** in the HUD), then tell it what to do: *"open Calculator and add 12 and 30"*. A red AI cursor flies to each button and clicks it while you watch. It reuses windows and browser tabs that are already open, asks "yes?" before anything risky, and stops the moment you press Esc twice or move your mouse. Windows only, free models.

  <img src="assets/pilot-demo.gif" alt="Pilot mode: asked to add 12 and 30, then multiply 7 by 8, a red AI cursor clicks Calculator's buttons by itself and gets 42, then 56" width="600">
- ⚡ **Sub-second replies.** Instant local path for time, volume, media, brightness, lock and app launching (~0.1 s, no model call). Cloud replies stream sentence by sentence.
- 🆓 **Free cloud brain.** NVIDIA Nemotron + OpenRouter `:free` models through [OmniRoute](https://github.com/cheaper-inference/OmniRoute), with automatic fallback between them.
- 🏠 **Local fallback.** Any [Ollama](https://ollama.com) model (default `qwen3.5:2b`, runs on a 4 GB GPU).
- 🧰 **Real tools.** Weather, web search, reminders + morning brief, Google Calendar, Gmail (read + draft), memory, files, clipboard, media keys, open/close apps, browser automation, "what's on my screen".
- 📱 **Telegram bot.** Text or voice notes in, voice replies out, locked to your own chat.
- 🛡️ **Safety built in.** Secret/OTP/card redaction before anything reaches a model, approval gates on side effects, an action log, CSRF + DNS-rebinding protection.
- 🧪 **The whole OpenJarvis framework.** Agents, skills, presets, memory backends, evals and the learning loop are all still here via the `ultron` CLI.

---

## How it fits together

```
 you ──voice──▶ orb / HUD ──▶ Ultron server (127.0.0.1:8000)
                                   │
                                   ├──▶ OmniRoute (127.0.0.1:20128) ──▶ NVIDIA Nemotron (free)
                                   │                                 └─▶ OpenRouter :free models
                                   └──▶ Ollama (127.0.0.1:11434) ── local fallback + vision
```

Everything listens on `127.0.0.1` only. Nothing is reachable from your network.

---

## Requirements

| | |
|---|---|
| OS | Windows 10/11 for the desktop orb and PC control. The server, CLI and HUD also run on macOS/Linux. |
| Python | 3.11 – 3.13 |
| [uv](https://docs.astral.sh/uv/getting-started/installation/) | Python package manager |
| [Node.js](https://nodejs.org) 22+ | HUD frontend + OmniRoute |
| [Ollama](https://ollama.com/download) | Local models (optional but recommended) |
| [Rust](https://rustup.rs) | Only for the native extension (`--group desktop-native`) |
| A microphone | For voice |

---

## 1. Install

> For a non-interactive / agent-driven PC voice-assistant setup checklist, see [`docs/getting-started/voice-assistant.md`](docs/getting-started/voice-assistant.md).

```bash
git clone https://github.com/codeWithNitish01/OpenUltron.git
cd OpenUltron
uv sync --extra desktop --extra voice --extra ultron-desktop --extra browser --group desktop-native
cd frontend && npm install && cd ..
```

Drop `--group desktop-native` if you do not have Rust installed; everything still works, a little slower.

---

## 2. Local LLM (Ollama)

1. Install Ollama from [ollama.com/download](https://ollama.com/download) and start it.
2. Pull the default fallback model (≈2 GB, runs on 4 GB VRAM or CPU):

   ```bash
   ollama pull qwen3.5:2b
   ```

3. Check it answers:

   ```bash
   ollama run qwen3.5:2b "Say hi in five words"
   ```

Want a different local model? Pull it and set `OMNIROUTE_LOCAL_FALLBACK=<model>` (step 5). The same model is used for "what's on my screen" unless you set `ULTRON_VISION_MODEL`.

**Fully offline?** Skip steps 3–4. Ultron answers from Ollama whenever OmniRoute is unreachable. Expect slower replies (≈2–3 s to first word on a mid-range GPU vs. under 1 s on the cloud).

---

## 3. Free NVIDIA Nemotron API key

NVIDIA hosts Nemotron models for free (rate-limited) on its developer API.

1. Go to **[build.nvidia.com](https://build.nvidia.com)** and sign in or create a free NVIDIA Developer account.
2. Search for **Nemotron** and open a model page.
3. Click **Get API Key** (sometimes shown as *Generate API Key*) and copy the key. It starts with `nvapi-`.
4. Keep it somewhere safe. You will paste it into OmniRoute in the next step, and optionally into `cloud-keys.env`.

**Optional second provider: OpenRouter.** Sign in at [openrouter.ai](https://openrouter.ai), open **Keys** → **Create Key** (starts with `sk-or-`). Models whose name ends in `:free` cost nothing. Having two providers means one being rate-limited does not stop Ultron.

> Free tiers change. If a model disappears, pick another free one in OmniRoute; no code changes needed.

---

## 4. OmniRoute (free model router)

OmniRoute is a local OpenAI-compatible gateway. Ultron sends every chat to it, and it tries your free models in order, falling back automatically.

1. Install and start it:

   ```bash
   npm install -g omniroute
   omniroute --no-open
   ```

   On Windows, set `OMNIROUTE_SERVER_HOST=127.0.0.1` first so it only listens locally (the desktop app does this for you).

2. Open the dashboard at **http://127.0.0.1:20128**.
3. Under providers, add **NVIDIA** with your `nvapi-…` key, and **OpenRouter** with your `sk-or-…` key if you have one.
4. Create a **combo** named exactly **`ultron-free`** and add models in this order:
   1. an NVIDIA Nemotron model (fast "lightning"/"nano" variants first, bigger ones second)
   2. one or two OpenRouter `:free` models
5. Keep client API-key auth **off** for local use. Ultron calls OmniRoute from the same machine without a key.

> **Keep OmniRoute's storage key stable.** OmniRoute encrypts saved provider keys. Put a fixed `STORAGE_ENCRYPTION_KEY` in `~/.omniroute/.env` (any long random string, e.g. `openssl rand -hex 32`). Without it, your saved keys become unreadable after a restart.

Using a different combo name? Set `OMNIROUTE_MODELS=<name>`.

### Or skip OmniRoute: use Gemini, OpenAI, Claude, GLM or any other AI directly

Put two lines in your keys file (step 5) and Ultron talks to that provider itself:

```ini
ULTRON_PROVIDER=gemini
GEMINI_API_KEY=your-key
```

| `ULTRON_PROVIDER` | Key name | Default model |
|---|---|---|
| `gemini` | `GEMINI_API_KEY` ([Google AI Studio](https://aistudio.google.com/apikey)) | `gemini-3.8-flash` |
| `openai` | `OPENAI_API_KEY` | `gpt-6-luna` |
| `claude` | `ANTHROPIC_API_KEY` | `claude-haiku-5-5` |
| `glm` | `ZAI_API_KEY` ([Z.ai](https://z.ai)) | `glm-5.3-flash` |
| `deepseek` | `DEEPSEEK_API_KEY` | `deepseek-chat` |
| `openrouter` | `OPENROUTER_API_KEY` | `nvidia/nemotron-3.5-lightning:free` |
| `nvidia` | `NVIDIA_API_KEY` | `nvidia/nemotron-3.5-lightning-30b-a3b` |
| `custom` | `ULTRON_API_KEY`, plus `ULTRON_API_BASE=https://…/v1` | set `ULTRON_BRAIN_MODEL` |

`custom` covers any other OpenAI-compatible service (Groq, Mistral, Together, LM Studio and so on). `ULTRON_BRAIN_MODEL=<model>` picks another model from your provider. If the provider fails, Ultron falls back to your local Ollama model. One provider at a time: for automatic failover between several, use OmniRoute.

---

## 5. Your keys file

Create `~/.openjarvis/cloud-keys.env` (on Windows: `C:\Users\<you>\.openjarvis\cloud-keys.env`). The desktop app loads it at start and never logs the values. It lives outside the repo, so it can never be committed.

```ini
# Required for the cloud brain (also stored in OmniRoute)
NVIDIA_API_KEY=nvapi-xxxxxxxx
OPENROUTER_API_KEY=sk-or-xxxxxxxx

# Optional: your name. Swapped in on THIS PC only, never sent to a cloud model.
ULTRON_CREATOR=YourName

# Optional: Telegram bot (get a token from @BotFather)
TELEGRAM_BOT_TOKEN=

# Optional: Gmail read + draft (use a Google "App password", not your real password)
GMAIL_ADDRESS=
GMAIL_APP_PASSWORD=

# Optional: Google Calendar secret iCal URL (Calendar settings → "Secret address in iCal format")
GOOGLE_CALENDAR_ICS=

# Optional tuning
ULTRON_HOME_CITY=
OMNIROUTE_LOCAL_FALLBACK=qwen3.5:2b
```

Then set the model in `~/.openjarvis/config.toml`:

```toml
[intelligence]
default_model = "ultron-free"
```

---

## 6. Run it

**Windows (desktop app with the orb):**

```powershell
.venv\Scripts\pythonw.exe -m ultron.ultron_desktop --open
```

or double-click **`Start Ultron.cmd`**. This starts OmniRoute and the Ultron server hidden, shows the tray icon and floating orb, and opens the HUD. Right-click the orb or tray icon for options (mute mic, private offline voice, quit).

**Any OS (server + HUD in the browser):**

```bash
uv run ultron gui
```

Then open **http://localhost:5173/ultron**.

**Talk to it:** say **"Ultron"**, then your question. Or click the core in the HUD.

> Only one listener runs at a time. While the HUD's mic is on, the floating orb pauses itself so you are not answered twice. Turn the HUD mic off (or close it) and the orb resumes within ~8 seconds.

---

## Troubleshooting

| Symptom | Fix |
|---|---|
| Orb doesn't react to "Ultron" | A HUD tab is listening (see the note above), or the wrong mic is picked. Check `~/.openjarvis/desktop.log` for `Listening on …` and `Wake check:` lines. |
| "Network error" opening the HUD | Vite listens on `localhost` (IPv6 on some PCs). Use `http://localhost:5173`, not `127.0.0.1`. |
| Empty replies from Nemotron | Leave `OMNIROUTE_REASONING` unset (default `none`). Reasoning mode spends the whole reply on hidden thinking. |
| Provider keys "expired" after restart | Set a fixed `STORAGE_ENCRYPTION_KEY` in `~/.omniroute/.env` and re-enter the keys once. |
| Slow first local reply | Normal: the model loads into memory once (10–20 s), then stays warm. |
| `ultron gui` won't start after an update | Close any open `ultron chat` window (it locks `ultron.exe`) and run `uv sync` again. |

Logs: `~/.openjarvis/desktop.log` (orb) and `~/.openjarvis/server.log` (server).

---

## Privacy and security

- **Local by default.** Telemetry, leaderboard uploads and update pings from upstream are disabled. The only data that leaves your PC is the chat you send to the cloud model, and you can go fully local.
- **Secrets are redacted** (API keys, OTPs, card numbers) from tool results before anything reaches a cloud model.
- **Your name stays local.** The creator name is inserted on your PC after the reply comes back.
- **Side effects need your "yes".** Sending email, power actions, moving files and similar are held until you confirm.
- **Localhost only,** with Origin + Host checks on every Ultron route (CSRF and DNS-rebinding protection).
- Screen reading uses a **local** vision model; screenshots never leave the machine.

Full write-up: [SECURITY-ASSESSMENT.md](SECURITY-ASSESSMENT.md). Found a vulnerability? Please open a private security advisory on GitHub instead of a public issue.

---

## The framework underneath

Everything from OpenJarvis is still available through the `ultron` CLI:

```bash
uv run ultron                     # chat in the terminal
uv run ultron init --preset deep-research --force
uv run ultron ask "Summarize this repo"
uv run ultron doctor              # check your setup
```

Presets (`morning-digest-*`, `deep-research`, `code-assistant`, `scheduled-monitor`, `chat-simple`), skills, memory, agents and evals are documented in [`docs/`](docs/).

## Contributing

```bash
uv sync --extra dev
uv run pytest tests/ -q
```

See [CONTRIBUTING.md](CONTRIBUTING.md). Good first contributions: new wake-word variants, more instant commands, macOS/Linux support for the desktop orb, translations, new voices.

## Roadmap

- [ ] One-click Windows installer
- [ ] macOS + Linux desktop orb
- [ ] Custom wake words from the settings drawer
- [ ] Ultron logo and artwork (the image assets still carry upstream branding)
- [ ] More free providers in the default OmniRoute combo

## FAQ

**Is it really free?** Yes. NVIDIA and OpenRouter both offer free, rate-limited tiers, and Ollama is free and fully local. You never need a credit card to run Ultron.

**Does it need a GPU?** No. Speech-to-text runs on the CPU. A 4 GB GPU makes the local fallback model faster; without one, Ollama runs on the CPU.

**Is my voice sent to the cloud?** No. The wake word and speech-to-text run locally. Only the text of your question goes to the cloud model, and only if you configured one.

**Why "Ultron"?** A villain-red take on the personal assistant. The `openjarvis` import name is kept so upstream updates still merge cleanly.

---

<div align="center">

**If Ultron is useful to you, a ⭐ helps other people find it.**

[![Star History](https://api.star-history.com/svg?repos=codeWithNitish01/OpenUltron&type=Date)](https://star-history.com/#codeWithNitish01/OpenUltron&Date)

</div>

---

## Support Ultron

Ultron is free and always will be. If it saves you time, a ⭐ on GitHub helps others find it, and a cup of coffee (or chai, tea, café…) keeps its one human building it.

<div align="center">

| From India · UPI | Outside India · USDT (ERC-20) |
| :---: | :---: |
| <img src="assets/donate-upi.png" alt="UPI QR code" width="180"> | <img src="assets/donate-usdt-erc20.png" alt="QR code for the USDT (ERC-20) donation address" width="180"> |
| Scan with any UPI app · a chai or coffee ☕ | `0x0FCC9898c5b9a3AC2961a05bAcd983405F3Bc584` |

</div>

> **Send only USDT or ETH on the Ethereum network (ERC-20) to the crypto address.** Tokens sent on another network (Tron/TRC-20, BNB Chain/BEP-20, and so on) can't be recovered.

### Early access for supporters

Every new feature reaches supporters first, then turns free for everyone about six weeks later, by itself. Nothing that works today will ever be locked.

1. Support Ultron any way above (or with GitHub Sponsors, coming soon).
2. Email **ultron.supporters@gmail.com** with the name you'd like on your key and how you supported (the UPI note or the transaction ID).
3. Paste the key you get back into **Settings → Supporter**.

A one-time chai of $9 / ₹499 or more gets a lifetime key. The key is checked offline: no account, no tracking.

### Hall of fame

The people who keep Ultron going. Supported it? Put your name (or handle) in the UPI note, or say hi in [Discussions](https://github.com/codeWithNitish01/OpenUltron/discussions), and you'll be listed here. Nothing is listed without your OK.

- *Your name could be first.* ✨

---

## Credits: OpenJarvis

Open Ultron would not exist without **[OpenJarvis](https://github.com/open-jarvis/OpenJarvis)**, created and owned by the **[open-jarvis](https://github.com/open-jarvis)** organization and developed at Stanford's **[Hazy Research](https://hazyresearch.stanford.edu/)** and **[Scaling Intelligence Lab](https://scalingintelligence.stanford.edu/)** ([Stanford SAIL](https://ai.stanford.edu/)), as part of the [Intelligence Per Watt](https://www.intelligence-per-watt.ai/) research initiative.

**OpenJarvis authors:** Jon Saad-Falcon, Avanika Narayan, Robby Manihani, Tanvir Bhathal, Herumb Shandilya, Hakki Orhun Akengin, Gabriel Bo, Andrew Park, Matthew Hart, Caia Costello, Chuan Li, Christopher Ré and Azalia Mirhoseini.

**What comes from OpenJarvis:** the framework itself: the engine layer (Ollama, vLLM, cloud engines), agents, tools and registries, memory and storage backends, skills, connectors, channels, presets, the eval suite, the learning loop, the Rust security crates, the CLI and the base web/desktop UI.

**What Open Ultron adds:** the voice assistant layer: desktop orb and tray app, offline "Ultron" wake word, the holographic HUD, the OmniRoute free-model engine with local fallback, the assistant brain and its tools (PC, browser, desktop control, reminders, calendar, Gmail, screen reading), the Ultron voice, Telegram voice notes, secret redaction for assistant tool output, and telemetry removal.

Open Ultron is a derivative work used under the [Apache License 2.0](LICENSE); the original copyright notice is kept and attribution is in [NOTICE](NOTICE). Project site: [openjarvis.stanford.edu](https://openjarvis.stanford.edu/). If you use the framework in research, please cite the original paper:

```bibtex
@misc{saadfalcon2026openjarvispersonalaipersonal,
      title={OpenJarvis: Personal AI, On Personal Devices},
      author={Jon Saad-Falcon and Avanika Narayan and Robby Manihani and Tanvir Bhathal and Herumb Shandilya and Hakki Orhun Akengin and Gabriel Bo and Andrew Park and Matthew Hart and Caia Costello and Chuan Li and Christopher Ré and Azalia Mirhoseini},
      year={2026},
      eprint={2605.17172},
      archivePrefix={arXiv},
      primaryClass={cs.LG},
      url={https://arxiv.org/abs/2605.17172},
}
```

Voice ID uses the [WeSpeaker](https://github.com/wenet-e2e/wespeaker) ResNet34 speaker model trained on VoxCeleb ([model](https://huggingface.co/Wespeaker/wespeaker-voxceleb-resnet34-LM), CC BY 4.0), run locally with onnxruntime.

Ultron is an independent project and is not affiliated with or endorsed by the OpenJarvis authors, NVIDIA, OpenRouter or OmniRoute.

## License

[Apache 2.0](LICENSE)
