"""
Bake a Synty sky dome (mesh + gradient texture) into an equirectangular
panorama suitable for engine skyboxes with IBL (Godot PanoramaSkyMaterial,
Bevy Skybox, etc.).

Usage:
  blender --background --python bake_skydome.py -- \
      <dome_fbx> <sky_texture> <out_png> [ground_hex_rgb]

The dome is rendered shadeless (emission) through a panoramic camera at the
dome center. Synty domes are hemispheres; the world background fills the
lower hemisphere — pass a ground color to keep IBL bounce plausible
(default 6a6f5e, a muted grass tone).
"""
import bpy
import sys
from pathlib import Path

argv = sys.argv[sys.argv.index("--") + 1:]
dome_fbx, sky_tex, out_png = argv[0], argv[1], argv[2]
ground_hex = argv[3] if len(argv) > 3 else "6a6f5e"
tint_hex = argv[4] if len(argv) > 4 else "ffffff"
ground_rgb = tuple(int(ground_hex[i:i + 2], 16) / 255.0 for i in (0, 2, 4))
tint_rgb = tuple(int(tint_hex[i:i + 2], 16) / 255.0 for i in (0, 2, 4))

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.fbx(filepath=dome_fbx)

# Shadeless sky material: texture straight into emission.
mat = bpy.data.materials.new("SkyBake")
mat.use_nodes = True
nodes = mat.node_tree.nodes
nodes.clear()
tex_node = nodes.new("ShaderNodeTexImage")
tex_node.image = bpy.data.images.load(sky_tex)
emit = nodes.new("ShaderNodeEmission")
out = nodes.new("ShaderNodeOutputMaterial")
mix = nodes.new("ShaderNodeMixRGB")
mix.blend_type = 'MULTIPLY'
mix.inputs["Fac"].default_value = 1.0
mix.inputs["Color2"].default_value = (*tint_rgb, 1.0)
mat.node_tree.links.new(tex_node.outputs["Color"], mix.inputs["Color1"])
mat.node_tree.links.new(mix.outputs["Color"], emit.inputs["Color"])
mat.node_tree.links.new(emit.outputs["Emission"], out.inputs["Surface"])

for obj in bpy.data.objects:
    if obj.type == 'MESH':
        obj.data.materials.clear()
        obj.data.materials.append(mat)

# World = ground fill for the lower hemisphere (Synty domes are hemispheres).
world = bpy.data.worlds.new("BakeWorld")
bpy.context.scene.world = world
world.use_nodes = True
bg = world.node_tree.nodes["Background"]
bg.inputs[0].default_value = (*ground_rgb, 1.0)
bg.inputs[1].default_value = 1.0

# Panoramic camera at the dome center, Z-up equirect.
cam_data = bpy.data.cameras.new("PanoCam")
cam_data.type = 'PANO'
cam_data.panorama_type = 'EQUIRECTANGULAR'
cam = bpy.data.objects.new("PanoCam", cam_data)
bpy.context.scene.collection.objects.link(cam)
# Raise the camera into the dome so the blue upper gradient reaches the
# horizon band of the equirect (isometric cameras mostly see near-horizon sky).
dome_top = max((max((obj.matrix_world @ v.co).z for v in obj.data.vertices)
                for obj in bpy.data.objects if obj.type == 'MESH'), default=10.0)
cam.location = (0.0, 0.0, dome_top * 0.45)
cam.rotation_euler = (1.5707963, 0.0, -1.5707963)  # look at horizon, +X forward
bpy.context.scene.camera = cam

scene = bpy.context.scene
scene.render.engine = 'CYCLES'
scene.cycles.samples = 16
scene.cycles.use_denoising = False
scene.render.resolution_x = 2048
scene.render.resolution_y = 1024
scene.render.image_settings.file_format = 'PNG'
scene.render.filepath = out_png
scene.view_settings.view_transform = 'Standard'  # keep Synty colors unmapped

Path(out_png).parent.mkdir(parents=True, exist_ok=True)
bpy.ops.render.render(write_still=True)
print(f"BAKED: {out_png}")
