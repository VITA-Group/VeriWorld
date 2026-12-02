"""Released Spring Line viewport geometry and Unreal TextRenderActor instructions."""

# Centers of the three resting balls in the released game's 960 x 540 front view.
LANE_CENTERS = (288 / 960, 480 / 960, 670 / 960)
REPLAY_PHASES = ("idle", "observing", "ready", "scoring", "review", "finished")
INPUT_LAYOUT = "spring_restart_button_v2"
SPRING_QUESTION = "Which spring sends its ball's center above the gold line?"


def spring_lane_centers(width, height):
    # The released camera keeps vertical FOV. Preserve its centers when the window resizes.
    return [.5 + (center * 960 - 480) * (height / 540) / width for center in LANE_CENTERS]


def replay_control(phase):
    """The button and shortcut expose this same task action for every native adapter."""
    if phase in REPLAY_PHASES:
        return {"label": "Replay", "kind": "restart", "action": {"game": "restart"}}
    return None


def replay_rect(width, height):
    """Shared top-right screen slot, in physical game-client pixels."""
    scale = height / 540
    return {"x": width - 199 * scale, "y": 29 * scale,
            "width": 147 * scale, "height": 40 * scale}


def replay_hit(x, y, width, height, phase):
    if replay_control(phase):
        box = replay_rect(width, height)
        if box["x"] <= x < box["x"] + box["width"] and box["y"] <= y < box["y"] + box["height"]:
            return "Replay", box
    return None, None


class ReplayButton:
    """A native HUD control. The adapter places both UE actors at the shared screen slot."""
    def __init__(self, make_backplate, make_text_actor, position_actors):
        self.plate = make_backplate()
        self.text = make_text_actor()
        self.position_actors = position_actors

    def layout(self, width, height):
        self.position_actors(self.plate, self.text, replay_rect(width, height), width, height)

    def draw(self, phase):
        control = replay_control(phase)
        if control:
            self.text.TextRender.K2_SetText(control["label"])
        for actor in (self.plate, self.text):
            actor.SetActorHiddenInGame(control is None)

    def close(self):
        self.text.K2_DestroyActor()
        self.plate.K2_DestroyActor()


def hit_at(x, y, width, height, centers, phase=None, layout=INPUT_LAYOUT):
    """Match the visible control. A missing phase decodes the original lane-only recordings."""
    if layout == "spring_replay_button_v1" and phase not in ("idle", "ready", "review", "finished"):
        return None, None
    key, box = replay_hit(x, y, width, height, phase)
    if key:
        return key, box
    if phase is not None and phase != "ready":
        return None, None
    edges = [centers[0] - (centers[1] - centers[0]) / 2,
             (centers[0] + centers[1]) / 2,
             (centers[1] + centers[2]) / 2,
             centers[2] + (centers[2] - centers[1]) / 2]
    top, bottom = height * .25, height * .98
    for idx in range(3):
        left, right = width * edges[idx], width * edges[idx + 1]
        if left <= x < right and top <= y < bottom:
            return "Digit" + str(idx + 1), {"x": left, "y": top, "width": right - left, "height": bottom - top}
    return None, None


def setup_hud():
    import vw_spring_game as game
    global _actors, _pc, _old_cursor, _replay_button, _guide_board, _answer_buttons, _model_camera, _compact
    ur = game.ur
    _actors = []
    _answer_buttons = []
    _model_camera = None
    _compact = False
    _pc = game.spring_pawn.GetController()
    _old_cursor = _pc.bShowMouseCursor
    _pc.SetIgnoreLookInput(True)
    _pc.SetIgnoreMoveInput(True)
    _pc.bShowMouseCursor = True
    def label(x, y, z, size, left=False):
        transform = game.spring_tf(x, y, game.spring_altitude + z)
        rotation = ur.CoreUObject.Rotator()
        rotation.Yaw = 180.
        transform.Rotation = ur.Engine.KismetMathLibrary.Conv_RotatorToQuaternion(rotation)
        actor = game.spring_world.SpawnActorEx(ur.Engine.TextRenderActor, transform, 1)
        component = actor.TextRender
        component.SetMobility(2)
        component.HorizontalAlignment = (ur.Engine.EHorizTextAligment.EHTA_Left if left
                                         else ur.Engine.EHorizTextAligment.EHTA_Center)
        component.VerticalAlignment = ur.Engine.EVerticalTextAligment.EVRTA_TextCenter
        component.WorldSize = size
        component.SetTextRenderColor(ur.CoreUObject.Color(255, 255, 255, 255))
        return actor

    # The play guide is in front of the balls, within the game's own render.
    game.spring_palette["guide-ink"] = (0, 0, 0)
    _guide_board = game.spring_prop("native-play-guide", "Cube", (-40., 0., 249.),
                                    (1., 300., 45.), "guide-ink")
    # Use the engine's opaque widget material so the guide stays legible under scene lights.
    flat = ur.StaticLoadObject(ur.Engine.MaterialInterface, None,
                               "/Engine/EngineMaterials/Widget3DPassThrough_Opaque.Widget3DPassThrough_Opaque")
    def ink(actor, color):
        mesh = actor.StaticMeshComponent
        mesh.SetMaterial(0, flat)
        mid = mesh.CreateDynamicMaterialInstance(0)
        mid.SetVectorParameterValue("TintColorAndOpacity", ur.CoreUObject.LinearColor(*color, 1.))
        mid.SetVectorParameterValue("BackColor", ur.CoreUObject.LinearColor(*color, 1.))
    ink(_guide_board, (.006, .010, .017))
    for size in (11.6, 9.6, 9.6, 9.6, 10.1):
        _actors.append(label(-42., 0., 249., size, left=True))
    for actor, line in zip(_actors, (
        SPRING_QUESTION,
        "Watch the three balls bounce. You get one answer.",
        "Click a spring or press 1 Left, 2 Center, or 3 Right.",
        "Space   Watch bounce     /     Replay or N   New round and bounce",
    )):
        actor.TextRender.K2_SetText(line)
    _actors[-1].TextRender.SetTextRenderColor(ur.CoreUObject.Color(255, 220, 130, 255))
    game.spring_palette["replay-ink"] = (7, 18, 26)
    def position(plate, text, rect, width, height):
        # The two actor planes have slightly different depths. Their rendered centers
        # both lie at x=834.5 on the reference frame; projection is linear in world Y.
        center_offset = (rect["x"] + rect["width"] / 2 - width / 2) * 540 / height
        ratio = center_offset / (834.5 - 480)
        for actor, x, y in ((plate, 0., 207.), (text, -1.4, 206.)):
            actor.K2_SetActorLocation(game.spring_v(x, y * ratio, game.spring_altitude + 250.), False)
    _replay_button = ReplayButton(
        lambda: game.spring_prop("native-replay-button", "Cube", (0., 207., 250.),
                                 (1., 84., 22.), "replay-ink"),
        lambda: label(-1.4, 206., 250., 11.),
        position,
    )
    ink(_replay_button.plate, (.003, .014, .019))
    for i, name in enumerate(("Left", "Center", "Right"), 1):
        plate = game.spring_prop("native-answer-" + name, "Cube", (-40., 0., 0.),
                                 (1., 62., 14.), "replay-ink")
        ink(plate, (.005, .030, .036))
        text = label(-42., 0., 0., 9.)
        text.TextRender.K2_SetText(f"{i}  {name}")
        _answer_buttons.append((plate, text))
    layout_hud(960, 540)


def layout_hud(width, height):
    import math
    import vw_spring_game as game
    global _hud_size
    _hud_size = width, height
    _replay_button.layout(width, height)
    scale = height / 540.
    width_ref = width / scale
    # The camera is fixed at X=-215, Z=128, pitch=-2 degrees, with a
    # 360 px focal length in its 540 px reference image. Intersect each
    # screen-space ray with the text or board plane used by this adapter.
    pitch = math.radians(-2.)
    cp, sp = math.cos(pitch), math.sin(pitch)
    def point(actor_x, px, py):
        dx = actor_x + 215.
        slope = (270. - py) / 360.
        dz = dx * (sp + slope * cp) / (cp - slope * sp)
        depth = dx * cp + dz * sp
        return ((px - width_ref * .5) * depth / 360., 128. + dz)
    def place(actor, x, px, py):
        y, z = point(x, px, py)
        actor.K2_SetActorLocation(game.spring_v(x, y, game.spring_altitude + z), False)
    left, right = 12., min(704., width_ref - 213.)
    # A narrower window fits the same instructions left of the Replay button.
    fit = max(.48, min(1., (right - left - 20.) / 595.))
    right = max(left + 20., right)
    top, bottom = 7., 11. + (33. if _compact else 117.) * fit
    cx, cy = (left + right) / 2, (top + bottom) / 2
    place(_guide_board, -40., cx, cy)
    yl, unused = point(-40., left, cy)
    yr, unused = point(-40., right, cy)
    unused, zt = point(-40., cx, top)
    unused, zb = point(-40., cx, bottom)
    _guide_board.SetActorScale3D(game.spring_v(.01, (yr - yl) / 100., (zt - zb) / 100.))
    for actor, row in zip(_actors, (14.5, 40., 59., 78., 101.)):
        place(actor, -42., left + 11., top + row * fit)
        actor.SetActorScale3D(game.spring_v(fit, fit, fit))
    for normalized_x, (plate, text) in zip(spring_lane_centers(width, height), _answer_buttons):
        px = normalized_x * width_ref
        # Place the answer row in front of the plinth so the floor cannot clip its labels.
        place(plate, -135., px, 510.)
        place(text, -136., px, 510.)
        yl, unused = point(-135., px - 61., 510.)
        yr, unused = point(-135., px + 61., 510.)
        unused, zt = point(-135., px, 494.)
        unused, zb = point(-135., px, 526.)
        plate.SetActorScale3D(game.spring_v(.003, (yr - yl) / 100., (zt - zb) / 100.))
        text.SetActorScale3D(game.spring_v(.50, .50, .50))


def draw(phase, message="", round_number=None):
    global _compact
    compact = phase in ("observing", "scoring")
    if _compact != compact:
        _compact = compact
        layout_hud(*_hud_size)
    for actor in _actors[1:]:
        actor.SetActorHiddenInGame(compact)
    states = {
        "idle": "Press Space to begin.",
        "observing": "Watch all three balls bounce.",
        "ready": "Select your answer below.",
        "scoring": "Firing your spring.",
        "review": (message or "Shot complete.") + "    Enter confirm controls  /  R revise",
        "finished": message or "Round complete.",
    }
    prefix = f"Round {round_number}   |   " if round_number is not None else ""
    status = prefix + states[phase]
    _actors[0].TextRender.K2_SetText(status if compact else SPRING_QUESTION)
    _actors[-1].TextRender.K2_SetText(status)
    _replay_button.draw(phase)
    for plate, text in _answer_buttons:
        plate.SetActorHiddenInGame(phase != "ready")
        text.SetActorHiddenInGame(phase != "ready")


def export_model_frame(folder, filename, width, height):
    """Render the current physics tick through an independent, HUD-free Unreal camera."""
    import math
    import vw_spring_game as game

    global _model_camera
    ur = game.ur
    manager = ur.Engine.GameplayStatics.GetPlayerCameraManager(0)
    if _model_camera is None:
        transform = game.spring_tf()
        transform.Translation = manager.GetCameraLocation()
        transform.Rotation = ur.Engine.KismetMathLibrary.Conv_RotatorToQuaternion(manager.GetCameraRotation())
        actor = game.spring_world.SpawnActorEx(ur.Engine.SceneCapture2D, transform, 1)
        capture = actor.CaptureComponent2D
        capture.bCaptureEveryFrame = False
        capture.bCaptureOnMovement = False
        capture.bAlwaysPersistRenderingState = True
        capture.bMainViewCamera = True
        capture.bInheritMainViewCameraPostProcessSettings = True
        # Explicit captures also need the main camera's horizontal field of view
        # adjusted from its reference aspect ratio to the model's fixed image size.
        aspect = manager.CameraCachePrivate.POV.AspectRatio
        half_fov = math.radians(manager.GetFOVAngle()) / 2
        capture.FOVAngle = math.degrees(2 * math.atan(math.tan(half_fov) * width / height / aspect))
        capture.CaptureSource = ur.Engine.ESceneCaptureSource.SCS_FinalColorLDR
        lib = ur.Engine.KismetRenderingLibrary
        target = lib.CreateRenderTarget2D(width, height, ur.Engine.ETextureRenderTargetFormat.RTF_RGBA8,
                                          ur.CoreUObject.LinearColor(0., 0., 0., 1.), False, False)
        target.TargetGamma = 2.2
        capture.TextureTarget = target
        for hidden in [game.spring_pawn, _guide_board, _replay_button.plate, _replay_button.text,
                       *_actors, *(member for button in _answer_buttons for member in button)]:
            capture.HideActorComponents(hidden, True)
        _model_camera = actor
    capture = _model_camera.CaptureComponent2D
    capture.CaptureScene()
    ur.Engine.KismetRenderingLibrary.ExportRenderTarget(capture.TextureTarget, folder, filename)


def close_hud():
    if _model_camera is not None:
        _model_camera.K2_DestroyActor()
    for plate, text in _answer_buttons:
        plate.K2_DestroyActor()
        text.K2_DestroyActor()
    _replay_button.close()
    _guide_board.K2_DestroyActor()
    for actor in _actors:
        actor.K2_DestroyActor()
    _actors.clear()
    _pc.bShowMouseCursor = _old_cursor
    _pc.SetIgnoreLookInput(False)
    _pc.SetIgnoreMoveInput(False)
