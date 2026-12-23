# Tandem, for coding agents

Tandem is a voice and screen assistant for macOS: a Swift menu-bar app and a Python "brain" that talks to model servers the user runs. This file is for you, the agent setting it up on someone's machines or changing it. People should read README.md.

The app was called Lookout: module names, `~/Library/Application Support/Lookout`, `~/.config/lookout` and `LOOKOUT_*` keep that name on purpose. Do not rename them.

## Setting it up for a user

Do the steps in order. Everything about this user's machines goes in `~/.config/lookout/config.toml`. Do not edit the code for it, and do not commit that file.

1. **Look first.** `sw_vers`, `sysctl -n machdep.cpu.brand_string hw.memsize`, `swift --version`. Needs macOS 14+, Swift 6, Apple Silicon. Ask the user whether the models run on this Mac or on another one, and which languages they speak. See what already runs: `curl -s localhost:PORT/v1/models` on 1234 (LM Studio), 11434 (Ollama), 8080 (llama.cpp), 8000 (vLLM).
2. **Chat model.** It must have **vision and tool calls**, behind an OpenAI-compatible `/v1/chat/completions`. Developed with Qwen4-35B-A3B at 8 bits. With less memory choose a smaller model that has both; expect more mistakes in clicking and in the whiteboard. Ask before downloading a model: they are tens of GB. If a server is already there, use it.
3. **Speech.** Pick one:
   - Any server with `/v1/audio/transcriptions`: set `speech_url = "http://HOST:PORT/v1"`. On the same Mac, `cohere-metal serve --port 8080` is one: https://github.com/BradleyFarquharson/cohere-metal (needs macOS 26 and Xcode 26).
   - `server/stt` in this repo: the same Cohere model, but it hears the user while they talk. Best when the models run on another Mac: words were ready in about 0.1 s, against 0.4 to 0.8 s over HTTP. See below.
4. **Settings.** `mkdir -p ~/.config/lookout && cp config.example.toml ~/.config/lookout/config.toml`, then change the addresses, the model id (exactly as `/v1/models` lists it) and `languages`. Keys go in a file named by `chat_key_file`; never print a key or put it in the TOML.
5. **Build.** `make app`, then `make doctor`. All four checks (chat, pictures, tools, speech) must say ok before you go on; each failure says what is wrong.
6. **Open.** `make open`. The user has to grant Microphone, Screen Recording and Accessibility in System Settings themselves. Do not try to do it for them.
7. **Try it.** `python3 app/scripts/brain_ctl.py live_text "what is on my screen?"` types a request to the running app. Then have the user click the microphone and say "Computer, what is on my screen?".

After changing settings or Python, quit and reopen Tandem. After changing Swift, run `app/scripts/bundle.sh` first.

### server/stt

On the Mac that runs the models (macOS 26, Xcode 26):

1. Export the model once, following cohere-metal's README ("Quick start", or "Use the 2.15B model instead of Nano").
2. `cd server/stt && swift build -c release`
3. Run `.build/release/lookout-stt` with `COHERE_METAL_DIR` set to the exported folder. To use it from another Mac also set `LOOKOUT_STT_HOST` to this Mac's address and `LOOKOUT_STT_KEY_FILE` to a file with a key; without a key it only listens on this Mac.
4. In the settings: `speech_url = "ws://HOST:8093"`. The same process answers OpenAI's API on `http://HOST:8094/v1` for other programs.

To keep it running, make a LaunchAgent with `KeepAlive`.

### When something is off

| Sign | Look at |
|---|---|
| It answers slowly | The model is thinking out loud: see `chat_extra`. Start the app with `LOOKOUT_STUDIO_TRACE=1` and read the times in `~/Library/Logs/Lookout/brain.log` |
| "I can't see the screen" | Screen Recording permission, or a model without vision |
| It says it did something and did not | The model or server is weak at tool calls: `make doctor`, then another model |
| It does not react to speech | The wake word (menu bar, Settings, Voice), then `brain.log`: `heard=` is what it understood |
| A server rejects a request | Some do not know `chat_template_kwargs`: set `chat_extra = {}` |
| The whiteboard fails | The server must support `response_format` with a JSON schema |
| Permissions are lost after each build | `app/scripts/bundle.sh` signs with the user's certificate if there is one; without one macOS sees a new app each time |

## Changing the code

| Where | What |
|---|---|
| `src/lookout/config.py` | every setting; add new ones here and to `config.example.toml` |
| `src/lookout/live/studio.py` | the conversation: speech in, model, tools, reply |
| `src/lookout/live/prompts.py` | what the model is told and which tools it has |
| `src/lookout/live/agent.py` | what each tool does (`tool_NAME`) |
| `src/lookout/live/sketch.py` | the whiteboard: when it may open, what it draws |
| `src/lookout/live/wake.py` | the wake word |
| `src/lookout/live/resolve.py` | finds "the Search button" on the screen |
| `src/lookout/live/instant.py` | "scroll down", "next tab", "click Refresh": done without the model |
| `src/lookout/safety` | what needs the user's confirmation |
| `app/Sources/LookoutApp` | menu, settings, history, onboarding |
| `app/Sources/LookoutClient` | bar and bubble, drawings, microphone, screen capture, input |
| `server/stt` | the speech server |

- **To add a tool:** a `_tool(...)` in `prompts.py`, a `tool_NAME` in `agent.py`, its name in the handler table there, a test.
- **Tests:** `make test-python` and `app/scripts/test.sh` (plain `swift test` may pick the wrong compiler). They use no network, no models and no real input; keep it so.
- **`bench/run.py`** gives the running app 18 everyday jobs in a practice Chrome window and counts what really changed. It takes over the screen for about two and a half minutes: ask the user first. Run it before and after a change to the prompts, the list of elements or clicking, twice each, because the model is not the same every time. Keep only what scores better or is faster at the same score.
- **Prompts are read again for every reply.** Keep them short, and try a change on the real model with several sentences, in each language the user speaks.
- **Do not loosen the safety gate,** the read-only list in `shell.py`, or the rule that sending, deleting and buying need the user's own words, unless the user asks for exactly that.
- Exact versions for dependencies. No telemetry. No keys, names or addresses of anyone's machines in the repo.
