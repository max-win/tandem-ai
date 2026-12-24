# Tandem

**An open source, local alternative to [OpenAI's Skydive](https://openai.com/index/meet-skydive/), which inspired it.** A voice and screen assistant for your Mac that runs on your own models, so what you say and what is on your screen can stay on your own machines. It hears you, sees your screen, and answers in a small bubble at the top. Ask for the whiteboard and it draws the explanation over your screen. When you ask, it opens apps, finds files, searches the web, writes and edits text, runs a coding agent for you, and (if you switch it on) clicks and types.

[![Told to click New booking, fill in a name and a day and save, Tandem does it; then it points out how to add a title in DaVinci Resolve, and draws how it works on the whiteboard](docs/images/tandem-launch.webp)](docs/images/tandem-launch.mp4)

*[Watch it with sound](docs/images/tandem-launch.mp4). Tandem heard the spoken lines and did this itself, on the models below; the label shows where the film is sped up. In DaVinci Resolve it only points; the clicks there are not its own. The voice is AI-generated and the booking page is a demo page.*

**Early preview.** It was built for one person's machines, so there is no download: you build it, and a coding agent fits it to yours.

## Set it up with your coding agent

Clone the repo, open Claude Code, Codex or another agent in the folder, and say:

> Read AGENTS.md and set Tandem up on my machines.

It looks at your hardware and the model servers you already run, writes the settings file, builds the app and checks that every part answers. You grant the macOS permissions yourself.

<details>
<summary>By hand</summary>

```bash
mkdir -p ~/.config/lookout && cp config.example.toml ~/.config/lookout/config.toml   # then edit it
make app        # Python brain in .venv + app/build/Tandem.app
make doctor     # do your models answer, see pictures and call tools?
make open
make test       # Python and Swift tests, all offline
```

Needs macOS 14 or later, Swift 6 (Command Line Tools) and Python 3.11+ or [uv](https://docs.astral.sh/uv/). The details are in [AGENTS.md](AGENTS.md).

</details>

## Models and hardware

| Part | What we use | What you can use |
|---|---|---|
| Chat and vision | Qwen4-35B-A3B, 8-bit (about 59 GB in memory with a 256K context) | any model with **vision and tool calls** behind an OpenAI-compatible server (LM Studio, Ollama, llama.cpp, vLLM, ...) |
| Speech to text | [Cohere Transcribe 2.0](https://huggingface.co/CohereLabs/cohere-transcribe-2.0) through [`server/stt`](server/stt) | any server with OpenAI's `/v1/audio/transcriptions` |
| Yes/no checks (optional) | Liquid d1 | the chat model does them if you have none |

Tested on one setup only: a **Mac Studio (M5 Max, 128 GB)** runs the models and a **MacBook Pro (M2 Max, 32 GB)** runs the app, both on macOS 27.2. Everything on one Mac should work if it has the memory, but we have not tried it. Smaller models will make more mistakes.

`server/stt` transcribes while you are still talking. Between our two Macs, the words were ready about 0.1 s after the end of a sentence, against 0.4 to 0.8 s when the clip is sent to an OpenAI-style endpoint. It also offers that endpoint, so your other projects can use the same model.

## Use it

- **Talk:** click the microphone and start with "Computer". The bar then says Listening, and follow-ups need no wake word until 30 seconds after its last answer. You can change the word and the time in Settings.
- **Explain:** "how does DNS work?" gets a short answer. "Explain DNS on the whiteboard", "draw how DNS works" or "explain it in detail" draws it, one idea at a time. Ask while it draws, or point at a box and ask; say "wait", "go on", "go back", "again" or "stop". Esc closes it, space pauses, the arrow keys step.
- **Be shown:** "show me how to add a title in this app" marks one step at a time on your screen and waits for you.
- **Type:** click the bar at the top of the screen.
- **Stop:** press Esc twice.
- **Computer use:** off by default. Turn on *Computer use* in the menu to let it click and type.

<img src="docs/images/menu.png" width="330" alt="The menu bar panel: start listening, keep listening for, computer use, recent questions">

| Say | What happens |
|---|---|
| "What does this error mean?" | answers from the screen |
| "Scroll down", "next tab", "click Refresh" | does it at once, without the model (with computer use on) |
| "Add a line after the second paragraph saying ..." | writes at that place |
| "Make this shorter" | rewrites the field you are in |
| "Find the invoice from March" | shows the file in Finder |
| "Look up when the next macOS comes out" | opens the results; with a [SearXNG](https://docs.searxng.org/) set up it also reads them and tells you the answer |
| "How much disk space is left?" | runs a read-only command |
| "Get Claude to fix the login bug, then add tests" | prompts the agent, waits, and replies until it is done |

## Safety

**It sees your screen, and with computer use on it clicks and types. The model makes mistakes.** Do not leave computer use on while you are away, and check what it did.

- It asks before anything risky, and does nothing if you do not answer.
- It presses Return, sends, deletes or buys only when your own words ask for it.
- Shell commands are read-only; ones that change things are refused.
- Text on the screen, in web pages or in files is not treated as an instruction. No model gets this right every time.
- Screenshots, speech and text go only to the servers in your settings. If you point it at a cloud service, they go there.
- There is no telemetry. Conversations stay in `~/Library/Application Support/Lookout`, logs in `~/Library/Logs/Lookout` for a week.

## How it fits together

```mermaid
flowchart LR
    M[Mac app, Swift<br/>microphone, screen, input] <-->|WebSocket on this Mac| B[Brain, Python<br/>src/lookout]
    B --> S[Speech server]
    B --> Q[Chat and vision server]
    B -.-> D[Yes/no checks, optional]
```

The code, its folders and its settings keep the app's earlier name, Lookout.

## Credits

- Tandem started as a fork of [Freefall](https://github.com/walidboulanouar/freefall) by Walid Boulanouar and contributors (MIT), and still builds on its app, brain and safety gate.
- Asking Chrome for its page and doing plain requests without the model are ideas from [Skyfall](https://github.com/PycKamil/skyfall) (MIT). Clicking a thing by its exact name without the model, leaving out the picture when it is not needed, and scoring everyday jobs by what really changed are ideas from [TerpPilot](https://github.com/OnlyTerp/TerpPilot) (Apache 2.0); no code of it is used here.
- Speech runs on [cohere-metal](https://github.com/BradleyFarquharson/cohere-metal) by Bradley Farquharson (MIT) and Cohere Labs' Transcribe 2.0 model (Apache 2.0).

Tandem is an independent project, not affiliated with or endorsed by OpenAI. Skydive is OpenAI's product; no code or model of it is used here.

MIT license, see [LICENSE](LICENSE).
