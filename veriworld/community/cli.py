"""Community subcommands for the public VeriWorld launcher."""
from __future__ import annotations

import asyncio
import json
import time

from .catalog import load_catalog, load_task, parse_json


def _json(value):
    return json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False)


async def _test_fixtures(task, build, output, port):
    from .runner import run_episode

    output.mkdir(parents=True, exist_ok=False)
    results = []
    for index, fixture in enumerate(task.fixtures, 1):
        folder = output / f"fixture-{index:03d}"
        receipt = await run_episode(task, seed=fixture.seed, build=build, output=folder,
                                    port=port, actions=fixture.actions)
        outcome = receipt["outcome"]
        results.append({"seed": fixture.seed, "expected": fixture.expected, "actual": outcome,
                        "matched": outcome == fixture.expected, "receipt": f"{folder.name}/receipt.json"})
        print(f"{folder.name} seed {fixture.seed}: expected {fixture.expected}, got {outcome}", flush=True)
    report = {"task": "extra/" + task.id, "version": task.version, "fixtures": results,
              "matched": all(case["matched"] for case in results)}
    (output / "fixtures-report.json").write_text(_json(report) + "\n", encoding="utf-8")
    print(output / "fixtures-report.json")
    return 0 if report["matched"] else 1


def community_command(args, root, paper_tasks, runtime_path):
    catalog_dir = root / "extra_benchmarks"
    if sum((args.list, args.validate_extra, args.test_extra)) > 1:
        raise ValueError("Choose one of --list, --validate-extra or --test-extra.")
    if args.list:
        tasks = load_catalog(catalog_dir, reserved=paper_tasks)
        for name in paper_tasks:
            print(name)
        for name in tasks:
            print("extra/" + name)
        return 0
    if args.task and not args.task.startswith("extra/"):
        raise ValueError("Community options require --task extra/<id>.")
    task = load_task(catalog_dir, args.task[6:], reserved=paper_tasks) if args.task else None
    if args.validate_extra:
        if args.answer or args.model or args.test_extra:
            raise ValueError("--validate-extra checks source structure and fixtures only.")
        tasks = [task] if task else load_catalog(catalog_dir, reserved=paper_tasks).values()
        for item in tasks:
            print(f"extra/{item.id} v{item.version}: {item.title} ({len(item.seeds)} seeds, {len(item.fixtures)} fixtures)")
        return 0
    if task is None:
        raise ValueError("Select a community task with --task extra/<id>.")
    if (args.smoke or args.check or args.protocol or args.move_budget is not None or args.rounds is not None
            or args.condition != "V" or args.variant != "standard" or args.grid_size != 5
            or args.level != "living_room" or args.target != "find_wooden_spoon_pot_view"):
        raise ValueError("This paper-task option does not apply to community units. See CONTRIBUTING.md.")
    if not 1 <= args.port <= 65535:
        raise ValueError("--port must be between 1 and 65535.")
    if args.test_extra:
        if args.seed is not None or args.model or args.answer:
            raise ValueError("--test-extra reads the seeds and answer sequences from fixtures.json.")
    elif bool(args.answer) == bool(args.model):
        raise ValueError("Choose --model CONFIG_NAME or supply one --answer JSON per decision.")
    seed = task.seeds[0] if args.seed is None else args.seed
    if seed not in task.seeds:
        raise ValueError(f"Seed {seed} is not declared for extra/{task.id}. Declared seeds: {task.seeds}")
    actions = [parse_json(value) for value in args.answer] if args.answer else None
    if actions and any(not isinstance(action, dict) for action in actions):
        raise ValueError("Each --answer must be a JSON object.")
    if args.dry_run:
        print(_json({"task": "extra/" + task.id, "version": task.version, "seeds": list(task.seeds) if args.test_extra else [seed],
                     "controller": "fixtures" if args.test_extra else "scripted" if actions else "vlm",
                     "model_config": args.model}))
        return 0
    build = runtime_path(args.build)
    if not build.is_file():
        raise ValueError(f"Runtime executable does not exist: {build}")
    output = (args.output or root / "runs" / f"extra_{task.id}_{time.time_ns()}").resolve()
    if args.test_extra:
        return asyncio.run(_test_fixtures(task, build, output, args.port))
    from .runner import run_episode
    receipt = asyncio.run(run_episode(task, seed=seed, build=build, output=output, port=args.port,
                                      actions=actions, model=args.model, configs=args.configs))
    print(_json({"outcome": receipt["outcome"], "receipt": str(output / "receipt.json")}))
    return 1 if receipt["outcome"] == "UNSCORED" else 0
