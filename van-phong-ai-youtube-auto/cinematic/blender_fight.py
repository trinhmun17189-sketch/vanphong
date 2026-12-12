
import bpy
import os
import sys
from mathutils import Vector

# ==========================================
# CINEMATIC 3D FIGHT - PHASE 1
# Blender 5 compatible PNG rendering
# ==========================================

def get_arg(name, default):
    args = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    for i, value in enumerate(args[:-1]):
        if value == name:
            return args[i + 1]
    return default


OUTPUT = os.path.abspath(
    get_arg("--output", "output/frames/frame_")
)
FRAMES = int(get_arg("--frames", "240"))
WIDTH = int(get_arg("--width", "1280"))
HEIGHT = int(get_arg("--height", "720"))

os.makedirs(os.path.dirname(OUTPUT), exist_ok=True)

# Clear scene
bpy.ops.object.select_all(action="SELECT")
bpy.ops.object.delete(use_global=False)


# Materials
def create_material(name, color, metallic=0.0, emission=0.0):
    material = bpy.data.materials.new(name)
    material.diffuse_color = (*color, 1)
    material.use_nodes = True

    shader = material.node_tree.nodes.get("Principled BSDF")
    shader.inputs["Base Color"].default_value = (*color, 1)
    shader.inputs["Metallic"].default_value = metallic
    shader.inputs["Roughness"].default_value = 0.4

    if emission:
        shader.inputs["Emission Color"].default_value = (*color, 1)
        shader.inputs["Emission Strength"].default_value = emission

    return material


ARMOR = create_material(
    "Midnight Armor", (0.012, 0.02, 0.04), 0.45
)

BLUE = create_material(
    "Electric Blue", (0.015, 0.42, 1.0), 0.25, 0.45
)

ORANGE = create_material(
    "Solar Orange", (1.0, 0.16, 0.025), 0.2, 0.4
)

GROUND = create_material(
    "Arena Graphite", (0.018, 0.027, 0.05), 0.3
)


# Primitive helpers
def create_sphere(name, location, scale, material):
    bpy.ops.mesh.primitive_uv_sphere_add(
        segments=20,
        ring_count=12,
        location=location
    )

    obj = bpy.context.object
    obj.name = name
    obj.scale = scale
    obj.data.materials.append(material)

    bpy.ops.object.shade_smooth()
    return obj


def create_limb(name, start, end, radius, material):
    a = Vector(start)
    b = Vector(end)
    direction = b - a

    bpy.ops.mesh.primitive_cylinder_add(
        vertices=16,
        radius=radius,
        depth=direction.length,
        location=(a + b) / 2
    )

    obj = bpy.context.object
    obj.name = name
    obj.data.materials.append(material)

    obj.rotation_mode = "QUATERNION"
    obj.rotation_quaternion = direction.to_track_quat("Z", "Y")

    bpy.ops.object.shade_smooth()
    return obj


# Fighter generator
def create_fighter(name, x, glow_material):
    root = bpy.data.objects.new(name + "_ROOT", None)
    bpy.context.collection.objects.link(root)

    objects = []

    # Torso
    objects.append(
        create_limb(
            name + "_TORSO",
            (x, 0, 1.0),
            (x, 0, 1.95),
            0.17,
            ARMOR
        )
    )

    # Head
    objects.append(
        create_sphere(
            name + "_HEAD",
            (x, 0, 2.2),
            (0.23, 0.22, 0.25),
            glow_material
        )
    )

    # Energy core
    objects.append(
        create_sphere(
            name + "_CORE",
            (x, 0, 1.48),
            (0.19, 0.18, 0.23),
            glow_material
        )
    )

    # Hip
    objects.append(
        create_sphere(
            name + "_HIP",
            (x, 0, 0.95),
            (0.22, 0.17, 0.16),
            ARMOR
        )
    )

    # Arms and legs
    for side in (-1, 1):
        shoulder = (x + side * 0.3, 0, 1.78)
        elbow = (x + side * 0.48, 0, 1.35)
        hand = (x + side * 0.58, 0, 1.08)

        hip = (x + side * 0.13, 0, 0.92)
        knee = (x + side * 0.2, 0, 0.48)
        foot = (x + side * 0.25, -0.04, 0.08)

        objects.append(
            create_sphere(
                name + "_SHOULDER",
                shoulder,
                (0.12, 0.12, 0.12),
                glow_material
            )
        )

        objects.append(
            create_limb(
                name + "_UPPER_ARM",
                shoulder,
                elbow,
                0.075,
                ARMOR
            )
        )

        objects.append(
            create_limb(
                name + "_FOREARM",
                elbow,
                hand,
                0.06,
                glow_material
            )
        )

        objects.append(
            create_sphere(
                name + "_FIST",
                hand,
                (0.105, 0.10, 0.10),
                ARMOR
            )
        )

        objects.append(
            create_limb(
                name + "_THIGH",
                hip,
                knee,
                0.095,
                ARMOR
            )
        )

        objects.append(
            create_limb(
                name + "_SHIN",
                knee,
                foot,
                0.065,
                glow_material
            )
        )

    # Attach body parts to fighter root
    for obj in objects:
        obj.parent = root
        obj.matrix_parent_inverse = obj.matrix_world.inverted()

    return root


# Create fighters
fighter_blue = create_fighter(
    "AZURE",
    -1.65,
    BLUE
)

fighter_orange = create_fighter(
    "EMBER",
    1.65,
    ORANGE
)


# Arena floor
bpy.ops.mesh.primitive_plane_add(
    size=200,
    location=(0, 0, 0)
)

floor = bpy.context.object
floor.name = "ARENA_FLOOR"
floor.data.materials.append(GROUND)


# Energy rings
for radius, material in (
    (3.0, BLUE),
    (4.8, ORANGE)
):
    bpy.ops.mesh.primitive_torus_add(
        major_radius=radius,
        minor_radius=0.025,
        major_segments=96,
        minor_segments=8,
        location=(0, 0, 0.025)
    )

    bpy.context.object.data.materials.append(material)


# Background pillars
for x in (-7, -5, 5, 7):
    bpy.ops.mesh.primitive_cube_add(
        size=1,
        location=(x, 1, 2.4)
    )

    pillar = bpy.context.object
    pillar.scale = (0.08, 0.08, 2.4)
    pillar.data.materials.append(ARMOR)


# Cinematic lighting
def create_area_light(
    name,
    location,
    energy,
    color,
    size,
    target
):
    bpy.ops.object.light_add(
        type="AREA",
        location=location
    )

    light = bpy.context.object
    light.name = name
    light.data.energy = energy
    light.data.color = color
    light.data.shape = "DISK"
    light.data.size = size

    light.rotation_euler = (
        Vector(target) - light.location
    ).to_track_quat("-Z", "Y").to_euler()


create_area_light(
    "BLUE RIM",
    (-4, -3, 6),
    1700,
    (0.05, 0.25, 1),
    5,
    (0, 0, 1)
)

create_area_light(
    "AMBER RIM",
    (4, 1, 5),
    1600,
    (1, 0.12, 0.025),
    4,
    (0, 0, 1)
)

create_area_light(
    "SOFT KEY",
    (0, -5, 7),
    1100,
    (0.7, 0.82, 1),
    6,
    (0, 0, 1)
)


# Cinematic camera
bpy.ops.object.camera_add(
    location=(0, -11, 4.0)
)

camera = bpy.context.object

camera.rotation_euler = (
    Vector((0, 0, 1.2)) - camera.location
).to_track_quat("-Z", "Y").to_euler()

camera.data.lens = 48
bpy.context.scene.camera = camera


# Fighter movement animation
for root, start_x, direction in (
    (fighter_blue, -1.65, 1),
    (fighter_orange, 1.65, -1)
):
    keyframes = [
        (1, start_x),
        (48, start_x),
        (72, start_x + direction * 0.55),
        (96, start_x + direction * 0.18),
        (144, start_x + direction * 0.68),
        (192, start_x),
        (FRAMES, start_x)
    ]

    for frame, x in keyframes:
        root.location.x = x
        root.keyframe_insert(
            data_path="location",
            frame=frame
        )


# Render configuration
scene = bpy.context.scene

scene.frame_start = 1
scene.frame_end = FRAMES
scene.render.fps = 24

scene.render.resolution_x = WIDTH
scene.render.resolution_y = HEIGHT
scene.render.resolution_percentage = 100

# Blender 5 compatible Eevee engine
scene.render.engine = "BLENDER_EEVEE"

# Render PNG frames instead of using FFMPEG as an image format
scene.render.image_settings.file_format = "PNG"
scene.render.image_settings.color_mode = "RGB"
scene.render.image_settings.color_depth = "8"
scene.render.use_file_extension = True

# Blender outputs frame_0001.png, frame_0002.png, etc.
scene.render.filepath = OUTPUT

scene.view_settings.view_transform = "AgX"

scene.render.threads_mode = "FIXED"
scene.render.threads = 4

# Render animation frames
bpy.ops.render.render(animation=True)

print("CINEMATIC PNG FRAMES READY:", OUTPUT)
