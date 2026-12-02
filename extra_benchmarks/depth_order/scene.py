"""Run inside the packaged Unreal runtime. Coordinates and sizes are in centimeters."""
import unreal_runtime as ur


def place_pillars(positions):
    world = ur.Engine.GetDefaultWorld()
    vector = ur.CoreUObject.Vector
    material = ur.StaticLoadObject(
        ur.Engine.MaterialInterface, None,
        "/Engine/BasicShapes/BasicShapeMaterial.BasicShapeMaterial",
    )
    meshes = {
        shape: ur.RuntimeCore.RuntimeglTFLibrary.LoadStaticMeshFromPath(
            f"/Engine/BasicShapes/{shape}.{shape}"
        )
        for shape in ("Cube", "Cylinder")
    }
    base_z = 2300.0

    def spawn(label, shape, location, size_cm, color):
        transform = ur.CoreUObject.Transform()
        transform.Translation = vector(location[0], location[1], base_z + location[2])
        transform.Scale3D = vector(*(value / 100.0 for value in size_cm))
        transform.Rotation = ur.Engine.KismetMathLibrary.Conv_RotatorToQuaternion(ur.CoreUObject.Rotator())
        actor = world.SpawnActorEx(ur.Engine.StaticMeshActor, transform, 1)
        actor.SetActorLabel("VW_DepthOrder_" + label)
        mesh = actor.StaticMeshComponent
        mesh.SetMobility(2)
        mesh.SetCollisionEnabled(0)
        mesh.SetStaticMesh(meshes[shape])
        mesh.SetMaterial(0, material)
        tint = mesh.CreateDynamicMaterialInstance(0)
        tint.SetVectorParameterValue("Color", ur.CoreUObject.LinearColor(*color, 1.0))
        return actor

    for actor in world.GetActorsOfClass(ur.Engine.StaticMeshActor):
        if actor.GetActorLabel().startswith("VW_DepthOrder_"):
            actor.K2_DestroyActor()

    spawn("floor", "Cube", (350.0, 0.0, -5.0), (1600.0, 2600.0, 10.0), (0.08, 0.105, 0.13))
    spawn("wall", "Cube", (880.0, 0.0, 240.0), (10.0, 2600.0, 500.0), (0.032, 0.045, 0.065))
    for distance in range(120, 865, 80):
        spawn(f"seam_{distance}", "Cube", (distance, 0.0, 0.1), (1.3, 2000.0, 0.2), (0.18, 0.20, 0.22))

    colors = {"blue": (0.008, 0.12, 0.85), "orange": (0.88, 0.13, 0.006)}
    pillars = {
        color: spawn(color, "Cylinder", (x, y, 82.0), (68.0, 68.0, 164.0), colors[color])
        for color, (x, y) in positions.items()
    }
    pawn = world.GetActorsOfClass(ur.Engine.GetGameMode().DefaultPawnClass)[0]
    pawn.K2_SetActorLocation(vector(0.0, 0.0, base_z + 106.0), False)
    direction = ur.CoreUObject.Rotator()
    direction.Pitch, direction.Yaw, direction.Roll = -4.0, 0.0, 0.0
    pawn.GetController().SetControlRotation(direction)
    return pillars


def camera_depths(pillars):
    import math
    manager = ur.Engine.GameplayStatics.GetPlayerCameraManager(0)
    eye = manager.GetCameraLocation()
    rotation = manager.GetCameraRotation()
    pitch, yaw = math.radians(rotation.Pitch), math.radians(rotation.Yaw)
    forward = (math.cos(pitch) * math.cos(yaw), math.cos(pitch) * math.sin(yaw), math.sin(pitch))
    if abs(eye.X) > 1.0 or abs(eye.Y) > 1.0 or abs(rotation.Pitch + 4.0) > 0.1 or abs(rotation.Yaw) > 0.1:
        return None  # Wait for the player camera manager to apply the new pose.
    depths = {}
    for color, actor in pillars.items():
        p = actor.K2_GetActorLocation()
        delta = (p.X - eye.X, p.Y - eye.Y, p.Z - eye.Z)
        depths[color] = sum(d * f for d, f in zip(delta, forward))
    return depths
