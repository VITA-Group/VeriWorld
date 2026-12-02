"""Unreal-side viewport for three vertical spring launchers. Heights are in centimeters."""
import math
import unreal_runtime as ur

spring_world = ur.Engine.GetDefaultWorld()
spring_v = ur.CoreUObject.Vector
spring_altitude = 2300.0
spring_ys = (-115.0, 0.0, 115.0)
spring_line = 170.0
spring_radius = 16.0
spring_mat = ur.StaticLoadObject(ur.Engine.MaterialInterface, None,
                                "/Engine/BasicShapes/BasicShapeMaterial.BasicShapeMaterial")
spring_actors = {}
spring_meshes = {}
spring_mids = {}
spring_last_compression = [None, None, None]
spring_palette = {
    "back": (19, 31, 47), "floor": (42, 61, 76), "plinth": (53, 82, 105),
    "edging": (92, 124, 140), "rubber": (32, 46, 57), "gunmetal": (95, 121, 138),
    "steel": (197, 216, 226), "chrome": (226, 233, 233), "tick": (88, 111, 122),
    "gold": (255, 188, 25), "ball": (225, 63, 48), "band": (255, 224, 196),
}


def spring_color(name):
    channels = []
    for n in spring_palette[name]:
        x = n / 255
        channels.append(x / 12.92 if x <= .04045 else ((x + .055) / 1.055) ** 2.4)
    return ur.CoreUObject.LinearColor(*channels, 1.)


def spring_tf(x=0., y=0., z=0., sx=1., sy=1., sz=1.):
    t = ur.CoreUObject.Transform()
    t.Translation = spring_v(float(x), float(y), float(z))
    t.Scale3D = spring_v(float(sx), float(sy), float(sz))
    t.Rotation = ur.Engine.KismetMathLibrary.Conv_RotatorToQuaternion(ur.CoreUObject.Rotator(0., 0., 0.))
    return t


def spring_paint(component, section, color):
    component.SetMaterial(section, spring_mat)
    mid = component.CreateDynamicMaterialInstance(section)
    mid.SetVectorParameterValue("Color", spring_color(color))
    return mid


def spring_actor(name, x, y, z, size=(1., 1., 1.)):
    actor = spring_world.SpawnActorEx(ur.Engine.StaticMeshActor, spring_tf(x, y, spring_altitude + z, *size), 1)
    actor.SetActorLabel("VW_SPRINGS_" + name)
    actor.StaticMeshComponent.SetMobility(2)
    actor.StaticMeshComponent.SetCollisionEnabled(0)
    spring_actors[name] = actor
    return actor


def spring_prop(name, shape, point, size, color):
    if shape not in spring_meshes:
        spring_meshes[shape] = ur.RuntimeCore.RuntimeglTFLibrary.LoadStaticMeshFromPath(
            "/Engine/BasicShapes/" + shape + "." + shape)
    a = spring_actor(name, *point, size=tuple(s / 100 for s in size))
    c = a.StaticMeshComponent
    c.SetStaticMesh(spring_meshes[shape])
    c.SetCastShadow(False)
    spring_mids[name] = spring_paint(c, 0, color)
    return a


def spring_coil_geometry(compression):
    # Sweep one round wire along a helix. Its wire diameter remains constant as the pitch changes.
    turns, samples, ring = 4.75, 100, 8
    radius, wire = 18., 2.3
    bottom, top = 5.5, 45.7 - compression
    length = top - bottom
    slope = length / (math.tau * turns)
    mag = math.hypot(radius, slope)
    vertices, normals, faces = [], [], []
    for j in range(samples + 1):
        u = j / samples
        angle = math.tau * turns * u
        co, si = math.cos(angle), math.sin(angle)
        for h in range(ring):
            a = math.tau * h / ring
            ca, sa = math.cos(a), math.sin(a)
            nx, ny, nz = co * ca - slope / mag * si * sa, si * ca + slope / mag * co * sa, -radius / mag * sa
            vertices.append(spring_v(radius * co + wire * nx, radius * si + wire * ny,
                                     bottom + u * length + wire * nz))
            normals.append(spring_v(nx, ny, nz))
            if j < samples:
                i = j * ring + h
                nxt = j * ring + (h + 1) % ring
                faces.extend([i, nxt, i + ring, nxt, nxt + ring, i + ring])
    return vertices, normals, faces


def spring_move(name, x, y, z):
    spring_actors[name].K2_SetActorLocation(spring_v(float(x), float(y), float(spring_altitude + z)), False)


def spring_render(heights, compressions):
    for lane, (y, z, c) in enumerate(zip(spring_ys, heights, compressions)):
        spring_move("ball" + str(lane), 0, y, z)
        spring_move("band" + str(lane), 0, y, z)
        spring_move("plate" + str(lane), 0, y, 46.5 - c)
        # Shorten the visible helix by the measured travel while keeping its lower seat fixed.
        if spring_last_compression[lane] is None or abs(spring_last_compression[lane] - c) > .018:
            ratio = (40.2 - c) / 40.2
            name = "wire" + str(lane)
            spring_actors[name].SetActorScale3D(spring_v(1., 1., float(ratio)))
            spring_move(name, 0, y, 5.5 * (1. - ratio))
            spring_last_compression[lane] = c


for spring_old in spring_world.GetActorsOfClass(ur.Engine.StaticMeshActor):
    if spring_old.GetActorLabel().startswith("VW_SPRINGS_"):
        spring_old.K2_DestroyActor()

# The wall and fine scale sit behind all three launchers. The gold bar is at the measured world height.
spring_prop("wall", "Cube", (75, 0, 122), (6, 2200, 500), "back")
spring_prop("floor", "Cube", (0, 0, -9), (1200, 2200, 16), "floor")
spring_prop("stage", "Cube", (2, 0, -3.2), (86, 383, 6.4), "plinth")
spring_prop("stage-edge", "Cube", (-41.0, 0, -1.6), (.8, 383, 1.4), "edging")
for spring_side in (-1, 1):
    sy = spring_side * 175.
    spring_prop("rail" + str(spring_side), "Cube", (64, sy, 120), (1.5, 1.15, 235), "tick")
    for mark in range(25, 231, 25):
        spring_prop("tick%d-%d" % (spring_side, mark), "Cube", (62, sy - spring_side * 2.8, mark),
                    (1.9, 6.6, .9), "tick")
spring_prop("threshold", "Cube", (3.5, 0, spring_line), (1.7, 350, 2.8), "gold")
for spring_side in (-1, 1):
    spring_prop("dot" + str(spring_side), "Sphere", (3.5, spring_side * 175., spring_line), (5., 5., 5.), "gold")

for spring_i, spring_y in enumerate(spring_ys):
    sid = str(spring_i)
    spring_prop("foot" + sid, "Cylinder", (0, spring_y, 1.2), (54, 54, 2.4), "rubber")
    spring_prop("rim" + sid, "Cylinder", (0, spring_y, 3.0), (52, 52, 2.), "gunmetal")
    spring_prop("collar" + sid, "Cylinder", (0, spring_y, 4.1), (45, 45, 1.3), "chrome")
    spring_prop("plate" + sid, "Cylinder", (0, spring_y, 46.5), (42, 42, 3), "chrome")
    spring_prop("ball" + sid, "Sphere", (0, spring_y, 64), (32, 32, 32), "ball")
    # The narrow equator stripe makes it possible to compare ball-center height with the bar.
    spring_prop("band" + sid, "Cylinder", (0, spring_y, 64), (32.12, 32.12, 1.35), "band")
    ca = spring_actor("wire" + sid, 0, spring_y, 0)
    cp = ca.AddComponentByClass(ur.ProceduralMeshComponent.ProceduralMeshComponent, False, spring_tf(), False)
    vv, nn, ii = spring_coil_geometry(0)
    cp.CreateMeshSection_LinearColor(0, vv, ii, nn, [], [], [], [], [], [], False, False)
    cp.SetCastShadow(False)
    spring_mids["wire" + sid] = spring_paint(cp, 0, "steel")

spring_pawn = spring_world.GetActorsOfClass(ur.Engine.GetGameMode().DefaultPawnClass)[0]
spring_pawn.K2_SetActorLocation(spring_v(-215., 0., spring_altitude + 128.), False)
spring_look = ur.CoreUObject.Rotator()
spring_look.Pitch, spring_look.Yaw, spring_look.Roll = -2.0, 0., 0.
spring_pawn.GetController().SetControlRotation(spring_look)
