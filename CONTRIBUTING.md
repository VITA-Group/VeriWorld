# Contribute a benchmark task

A community task is a seeded Unreal scene, a question or action sequence, and a verifier. Fork VeriWorld, add one folder under `extra_benchmarks/`, and open a pull request. Once the PR is merged, anyone using that revision can find the task with `python run_task.py --list` and run it as `extra/<id>`. Community tasks have their own namespace alongside the published paper tasks.

## Build a unit

Create a branch in your fork. Start from the working [pillar depth example](extra_benchmarks/depth_order/) and give your folder a unique lowercase snake_case ID, such as `bridge_clearance`. Keep the task and its helpers in that folder. The launcher discovers it automatically.

| File | What to put in it |
| --- | --- |
| `task.json` | The discovery metadata. Use the same ID as the folder, a positive integer version, a title, a description and a nonempty list of distinct integer seeds. |
| `task.py` | One top-level `async def run(episode)` that sets up the scene, asks for actions and returns a verdict. |
| `fixtures.json` | Reference action sequences and their expected outcomes. Include a legal success and a legal failure on the same seed. |
| `README.md` | The player’s objective, observations, action fields and units, seed behavior, verifier rule, runtime dependencies and instructions to replay the fixtures. Document any optional player controls here. |

The depth task's `task.json` uses all five manifest fields.

```json
{
  "id": "depth_order",
  "version": 1,
  "title": "Pillar depth order",
  "description": "Choose which of two equally tall, colored pillars is closer to the camera in a rendered Unreal scene.",
  "seeds": [0, 1]
}
```

The engine starts in the `Untitled` level for each episode. Use `episode.engine` to build and inspect the scene, `episode.seed` to reproduce the initial state, and `episode.output` as the directory for observations. To give the model standing instructions, call `episode.set_system_prompt(text)` before the first decision. Use `action = await episode.ask(prompt, images=[frame])` once per decision. A text-only decision can omit `images`. When the question is already clear from the instructions, an image-only turn can use `await episode.ask(images=[frame])`. Supply frames as an ordered sequence of PNG, JPEG or WebP files under `episode.output`. The VLM receives the observation and prior messages and returns one JSON object.

Validate the action fields and ranges before applying them. Return `{"passed": True, "evidence": {...}}` for success or `{"passed": False, "evidence": {...}}` for a legal unsuccessful action sequence. Return JSON-compatible measurements in `evidence`. Raise an exception for an unusable observation, invalid response or failed scene setup so the episode is recorded as `UNSCORED`. Keep answer keys and verifier-only state out of the prompt and frames. For example, the depth task sends one RGB frame and asks for a color. Its verifier measures the actual camera-space depths of the two pillar centers. [Depth task implementation](extra_benchmarks/depth_order/task.py)

Reference fixtures supply one JSON object per decision, in order. The example reverses the depth ordering on seed 1, so always choosing blue fails on that seed.

```json
[
  {"seed": 0, "actions": [{"pillar": "blue"}],   "expected": "PASS"},
  {"seed": 0, "actions": [{"pillar": "orange"}], "expected": "FAIL"},
  {"seed": 1, "actions": [{"pillar": "orange"}], "expected": "PASS"},
  {"seed": 1, "actions": [{"pillar": "blue"}],   "expected": "FAIL"}
]
```

Every fixture uses a declared seed and a nonempty action list. Include contrasting, distinct sequences for at least one seed. For a multi-turn task, supply the action for the second decision as the second object in the same list, and so on. Missing or unused actions leave the fixture unscored.

When revising a merged unit, increment its version if the observations, action contract, seed behavior or scoring change. The runner records the version in its receipts so reviewers can distinguish results from different revisions.

## Test locally

Run the following from the repository root. Substitute your task ID once you have copied the example. These first two commands inspect the catalog without starting Unreal or importing the submitted task.

```sh
python run_task.py --validate-extra
python run_task.py --list
```

Install the host dependencies with `python -m pip install -r requirements.txt`. Extract the packaged runtime for your platform and set `VERIWORLD_BUILD` to the full path of the shipping executable, or pass `--build` followed by that path. [Runtime download and extraction](RELEASE_DOWNLOADS.md)

```sh
python run_task.py --task extra/depth_order --test-extra --output runs/depth-order-check
```

This starts a fresh offscreen Unreal session for each fixture and uses the supplied actions without a model account. Inspect `runs/depth-order-check/fixtures-report.json` for the expected and observed outcomes. Follow its receipt paths to see each decision's prompt, frame, action and verifier evidence. An expected FAIL counts as a matching test. The command returns a nonzero exit status on any mismatch, including an unscored fixture. For a second run, use a fresh output path or omit `--output` to generate one.

To try an individual answer in Bash, use the following command. For a multi-turn task, repeat `--answer` once per decision.

```bash
python run_task.py --task extra/depth_order --seed 0 --answer '{"pillar":"blue"}'
```

To evaluate a VLM, set up a named provider configuration and supply that name. This path sends real model requests. [API configuration](API_CONFIGURATION.txt)

```sh
python run_task.py --task extra/depth_order --seed 1 --model example-model --configs model_configs.json
```

## Optional human and computer-use controls

The community CLI runs VLM and scripted controllers. To make the same task playable by a person or a computer-use agent, contribute a separate player adapter alongside the unit. Connect it to the live Unreal scene, present the same question and frames, and map keyboard, mouse or widget events to the same JSON actions and verifier. For the depth task, a proposed player could display **Blue** and **Orange** buttons. Clicking **Blue** would produce `{"pillar":"blue"}`, which you can replay with `--answer`. Keep session controls such as Replay in the player UI. Document how to start the adapter and which observations and controls each participant gets.

## Open and review the pull request

1. Push your task branch to your fork. [Open a community benchmark PR](https://github.com/VITA-Group/VeriWorld/compare?expand=1&template=community_benchmark.md), choose **compare across forks**, and select your branch as the head and `VITA-Group/VeriWorld:main` as the base. The [PR template](.github/PULL_REQUEST_TEMPLATE/community_benchmark.md) is also available to copy.
2. Include the task ID and version, runtime build and platform, exact test command, and the expected and actual fixture outcomes. A rendered observation and the relevant verifier measurements let a reviewer check what the player saw and why the answer scored as it did. Share the pertinent evidence in the PR and keep generated runs and model credentials out of the submission.
3. The PR workflow checks task discovery, file formats and the shared runner on a hosted CPU worker. Maintainers can also run `--validate-extra` locally before executing submitted code. After code review, run `--test-extra` on the packaged runtime, inspect a passing and a failing receipt, and check that the public observations support the decision. Once the checks agree, merge the folder. The task appears in the launcher on the merged revision without a central registry edit.
