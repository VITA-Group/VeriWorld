# Play an Unreal test for VLMs

**Which spring sends its ball's center above the gold line?** Play the live Spring Line level in the released Unreal binary. A second window shows the clean images and question a VLM receives. Keyboard and mouse answers go to the same native CUDA verifier as a model's answer.

## Install on Windows

Use 64-bit Windows, an NVIDIA GPU with a CUDA-capable driver, Git, and the standard Windows distribution of Python 3.13 with Tcl/Tk. Download **native-playtest-kit.zip** into a writable workspace. Open PowerShell there and run the following commands. The released engine is a separate download. Allow at least 10 GiB for the download parts and assembled archive plus space for extraction.

```powershell
Expand-Archive -LiteralPath .\native-playtest-kit.zip -DestinationPath .
git clone https://github.com/VITA-Group/VeriWorld.git VeriWorld
git -C VeriWorld checkout --detach 1ae377c5211a851502989e9fca9ca7b72c60f02a
py -3.13 -m venv .venv
$py = (Resolve-Path .venv\Scripts\python.exe).Path
& $py -m pip install -r .\VeriWorld\requirements.txt
& $py .\VeriWorld\download_veriworld.py windows --output downloads
& $py -m zipfile -e .\downloads\VeriWorld-Windows-hardened-F.zip .\runtime
& ".\native-playtest\Play Spring Line.cmd"
```

The source checkout, virtual environment and extracted runtime are siblings of `native-playtest`. With this layout, double-click **Play Spring Line.cmd** to play again. The downloader verifies the archive parts and the assembled file. The playtest checks the release source helpers, complete cooked package and Shipping executable. Windows release F uses SHA-256 `423264d1312305b84b23388dbb2f8a64f61a957172cc79eb0660e3624d9b8dcd`. [Engine release](https://github.com/yanyanzheng96/VeriWorld-release/releases/tag/paper-artifacts-2026-11-03-rc1) · [Pinned source](https://github.com/VITA-Group/VeriWorld/tree/1ae377c5211a851502989e9fca9ca7b72c60f02a)

With an existing installation, set `VERIWORLD_SOURCE` to the release checkout and `VERIWORLD_BINARY` to the full path of `demo1-Win64-Shipping.exe`. You can also pass `--source` and `--binary` to the launcher. Keep the extracted runtime's directory structure intact. To use the loose files from a Pages checkout, launch its `native-playtest` directory with these variables and an environment containing the packages in `requirements.txt`. All tutorial modules needed for Spring Line are included in this directory.

## Play and inspect a decision

1. On the first round, press **Space** to watch the three balls bounce. Press Space again to rewatch the same question.
2. Choose a lane by clicking the spring or its answer button, or press **1** for left, **2** for center, or **3** for right. The release fires that spring and measures whether the ball's center clears 170 cm.
3. Click **Replay** or press **N** to start a new round. The new trial bounce starts automatically. Each new game has a new seed, answer budget and conversation.
4. After answering, press **Enter** to confirm the controls or **R** to request changes. Confirmation records the human review for this version of the interface.

In the Inspector, **Messages** shows the task question and the four native observations at 0.000, 0.317, 0.500 and 0.692 seconds. The model camera excludes player controls. During human or computer-use play the Inspector shows the recorded gesture and its task answer. During model play it displays the actual provider reply. Use **Copy request JSON** for the full request including images. **Game API** shows the underlying player controls and verifier events. **History** keeps the earlier decisions.

## Run the same question with an agent

From the workspace above, use a new output folder for each session. Confirm one completed human round before starting the computer-use or API condition. The command below assumes you play and confirm the first round. After a restart, use the confirmed round's own `rounds/<id>/receipt.json`.

```powershell
& $py .\native-playtest\native_play.py --mode human --output runs\human-01
& $py .\native-playtest\native_play.py --mode computer_use --approved-run runs\human-01\receipt.json --output runs\computer-01
```

Run the sessions one at a time. Give a computer-use agent the Unreal window, keyboard and mouse. A direct API run uses `--mode api` with the same approved receipt. The harness plays the trial and offers one question. Read `GET /api/session` and `GET /api/vlm/request` on the printed loopback address. At `ready`, a direct controller can submit `{"id":"<current round id>","action":{"spring":"center"}}` to `POST /api/action`. Watching and restarting are player controls.

For a Chat Completions provider, copy the release's example config locally, configure a vision-capable model, and set the credential through the environment variable named by your config. The model ID supplied to the game must match the request and returned model ID. Start the game and driver in separate PowerShell terminals from the same workspace. In the second terminal, set `$py = (Resolve-Path .venv\Scripts\python.exe).Path`.

```powershell
Copy-Item .\VeriWorld\model_configs.example.json .\model_configs.json
# Configure the endpoint, name and model ID in model_configs.json before continuing.
& $py .\native-playtest\native_play.py --mode api --approved-run runs\human-01\receipt.json --vlm-model YOUR_MODEL_ID --output runs\model-01
# Second terminal
& $py .\native-playtest\native_vlm_driver.py --game-url http://127.0.0.1:18784 --model-config .\model_configs.json --model YOUR_CONFIG_ENTRY --once
```

The driver posts the canonical request to your configured endpoint and returns the provider response to the game. Select an endpoint that supports multiple ordered image inputs. The native game, question, player controls and verifier run locally.

By default the launcher stores each session under `native-playtest/runs/native_playtest/`. Inspect `active-round.json` to locate the active round's receipt. Previous rounds retain their own score or unfinished status. To inspect a completed run later, pass its session receipt and operation journal to `native_inspector.py`. Use `native_replay.py --help` to validate a recorded control trace and repeat verification with the release.

## Adapt a task

Define the question and the value the verifier consumes. Show the same question in the level and choose a keyboard or pointer control that emits that value. Spring Line maps a click or numeric key to a lane, for example `{"spring":"center"}`. A task asking for force could instead emit a measured value when the player releases a drag control. Keep navigation and trial preparation in the game operation journal.

The Spring Line adapter in `native_spring.py` supplies its decision phases, prompts, clean capture, legal answers, physics and verifier. Its HUD and hit regions are in `native_input_scene.py`. `native_play.py --game module:Class` loads a trusted local adapter. The conversation recorder supports ordered media, optional text, prior turns and explicitly configured video inputs. The included `agent-tutorial-kit/` files are the Spring Line dependency subset of the public agent tutorial.
