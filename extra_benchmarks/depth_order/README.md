# Pillar depth order

Two equally tall pillars stand on a marked floor. From a single RGB frame, choose the pillar closer to the camera. Perspective, the floor lines, and the pillar bases provide visible depth cues. The task requires the standard packaged Unreal runtime (tested with Windows release F) and its built-in basic shapes. It uses no custom levels or downloaded assets.

![Actual seed 0 observation with blue and orange pillars on a lined floor](preview.png)

## Observation and answer

The player receives one clean PNG and the question. Return a single-field JSON object, either `{"pillar":"blue"}` or `{"pillar":"orange"}`. The seed, scene transforms, and measured depths are private to the runner during the decision. A legal wrong color earns FAIL. Malformed answers leave the episode unscored.

## Fixtures and verifier

Seeds 0 and 1 exchange the two forward distances while keeping the blue pillar on the left and the orange pillar on the right. The blue pillar is closer on seed 0 and the orange pillar is closer on seed 1. Each published seed has both a passing and a deliberately failing action sequence in `fixtures.json`. To extend the unit with mirrored left/right placement, add seeds 2 and 3 to `task.json` and corresponding cases to `fixtures.json`.

The verifier reads both pillar centers and the active camera in the running engine. It projects each camera-to-center vector onto the camera's forward direction in centimeters. The smaller positive depth is the correct answer. The saved evidence includes both measured depths and the submitted color. A missing scene, unsettled camera, invalid readback, or failed screenshot is an execution error.

`task.py` supplies the host-side decision and verifier. `scene.py` builds the geometry and reads the scene inside the engine.

With the release runtime configured, reproduce all four cases from the repository root:

```sh
python run_task.py --task extra/depth_order --test-extra
```
