"""
Batch convert FBX files to glTF using Blender.
Usage: blender --background --python convert_fbx_to_gltf.py -- <input_dir> <output_dir> [--rename PRESET]

The optional --rename flag applies a bone-name remap during import. Use it for
animation packs whose bone naming doesn't match our character GLBs.

Supported presets:
  mixamo  — Mixamo's `mixamorig:*` naming → humanoid bone names
            (collapses Mixamo's 4-bone spine onto a 3-bone spine)
"""
import bpy
import re
import sys
import os
from pathlib import Path


# Bone-name remap presets. Apply during import: every imported bone whose
# original name is a key gets renamed to the value before glTF export.
# Bones not in the dict keep their original name.
#
# Mixamo → humanoid: maps Adobe's mocap rig to a standard humanoid rig.
# - Mixamo has 4 spine bones (Spine, Spine1, Spine2, Spine3); target has 3
#   (Spine_01..03). We map Spine→Spine_01, Spine1→Spine_02, Spine2→Spine_03.
#   The deepest spine (Spine3) maps to a "drop" name that won't match any
#   target bone — Bevy will silently skip those tracks. Body silhouette still
#   animates correctly via the three real spine bones.
# - Mixamo's LeftUpLeg/RightUpLeg → UpperLeg_L/_R (same for arms, etc.)
# - Mixamo's finger naming differs more substantially. We map the primary thumb
#   and index/middle bones; the rest fall through unmapped (right-hand fingers
#   are sub-pixel at our isometric zoom — invisible).
RENAME_PRESETS = {
    "mixamo": {
        "mixamorig:Hips":            "Hips",
        "mixamorig:Spine":           "Spine_01",
        "mixamorig:Spine1":          "Spine_02",
        "mixamorig:Spine2":          "Spine_03",
        "mixamorig:Spine3":          "_MIXAMO_DROP_Spine3",
        "mixamorig:Neck":            "Neck",
        "mixamorig:Head":            "Head",
        "mixamorig:HeadTop_End":     "_MIXAMO_DROP_HeadTop",

        "mixamorig:LeftShoulder":    "Clavicle_L",
        "mixamorig:LeftArm":         "Shoulder_L",
        "mixamorig:LeftForeArm":     "Elbow_L",
        "mixamorig:LeftHand":        "Hand_L",
        "mixamorig:LeftHandThumb1":  "Thumb_01",
        "mixamorig:LeftHandThumb2":  "Thumb_02",
        "mixamorig:LeftHandThumb3":  "Thumb_03",
        "mixamorig:LeftHandIndex1":  "IndexFinger_01",
        "mixamorig:LeftHandIndex2":  "IndexFinger_02",
        "mixamorig:LeftHandIndex3":  "IndexFinger_03",
        "mixamorig:LeftHandMiddle1": "Finger_01",
        "mixamorig:LeftHandMiddle2": "Finger_02",
        "mixamorig:LeftHandMiddle3": "Finger_03",

        "mixamorig:RightShoulder":   "Clavicle_R",
        "mixamorig:RightArm":        "Shoulder_R",
        "mixamorig:RightForeArm":    "Elbow_R",
        "mixamorig:RightHand":       "Hand_R",
        # Right-hand fingers stay unmapped; character GLBs may have them
        # under `.001` suffix due to a Blender import quirk. At our isometric
        # zoom these tracks no-op invisibly.

        "mixamorig:LeftUpLeg":       "UpperLeg_L",
        "mixamorig:LeftLeg":         "LowerLeg_L",
        "mixamorig:LeftFoot":        "Ankle_L",
        "mixamorig:LeftToeBase":     "Ball_L",
        "mixamorig:LeftToe_End":     "Toes_L",

        "mixamorig:RightUpLeg":      "UpperLeg_R",
        "mixamorig:RightLeg":        "LowerLeg_R",
        "mixamorig:RightFoot":       "Ankle_R",
        "mixamorig:RightToeBase":    "Ball_R",
        "mixamorig:RightToe_End":    "Toes_R",
    },
}


def apply_rename(rename_dict):
    """Rename every bone in every Armature in the currently-loaded scene."""
    if not rename_dict:
        return 0
    renamed = 0
    for obj in bpy.data.objects:
        if obj.type != 'ARMATURE':
            continue
        for bone in obj.data.bones:
            if bone.name in rename_dict:
                bone.name = rename_dict[bone.name]
                renamed += 1
    # Animation curves reference bone names via their data path
    # (`pose.bones["mixamorig:Hips"].rotation_quaternion`). Renaming bones in
    # the Armature automatically updates these because Blender uses live
    # references, not strings — provided we use bone.name = "..." rather than
    # editing through animation data directly.
    return renamed




# ── Material / texture resolution ────────────────────────────────────────────
# Synty FBX files reference textures by absolute paths from the authoring
# machine, so Blender's FBX import yields textureless (white) materials.
# After import we locate the pack's texture directory and wire the correct
# atlas into each material's Base Color, so the exported GLB is
# self-contained: meshes + materials + embedded textures.

TEXTURE_EXTS = ('.png', '.tga', '.jpg', '.jpeg')


def _find_texture_dir(fbx_path: Path, input_root: Path):
    """Nearest ancestor of the FBX (up to input_root) with a Textures dir."""
    for parent in [fbx_path.parent, *fbx_path.parents]:
        cand = parent / "Textures"
        if cand.is_dir():
            return cand
        if parent == input_root:
            break
    return None


def _pack_textures(fbx_path: Path, input_root: Path):
    tdir = _find_texture_dir(fbx_path, input_root)
    if tdir is None:
        return []
    return [p for p in tdir.rglob("*")
            if p.suffix.lower() in TEXTURE_EXTS and "normal" not in p.stem.lower()]


def _guess_texture(mat_name: str, textures):
    """Best-effort material name → texture file mapping (Synty conventions)."""
    base = mat_name.lower().replace("_mat", "_texture").replace(" ", "")
    base = base.split(".")[0]  # strip Blender .001 suffixes
    # Exact stem match.
    for t in textures:
        if t.stem.lower().replace(" ", "") == base:
            return t
    # Synty custom-shader prefix match: "grassSHD10" → strip SHD/number suffix
    # → prefix "grass" → matches "Grass_01.tga".  Handles grass, groundCover,
    # flower, etc. without hard-coding material names.
    prefix = re.sub(r'(?i)(shd|mat|_mat|\d).*$', '', mat_name.lower())
    prefix = prefix.replace("_", "").replace(" ", "")
    if len(prefix) >= 4:
        for t in textures:
            if t.stem.lower().replace("_", "").startswith(prefix):
                return t
    # Broad partial overlap for long names.
    for t in textures:
        stem = t.stem.lower()
        if base and len(base) > 8 and (base in stem or stem in base):
            return t
    # Synty primary atlas: <Pack>_Texture_01_A or bare <Pack>_Texture_01
    # (Nature Biomes packs drop the _A suffix).
    for marker in ("texture_01_a", "texture_01"):
        primary = [t for t in textures if marker in t.stem.lower()
                   and "saturated" not in t.stem.lower()]
        if primary:
            return primary[0]
    if len(textures) == 1:
        return textures[0]
    return None


def fix_materials(fbx_path: Path, input_root: Path) -> int:
    """Attach pack textures to materials that lost theirs in FBX import."""
    textures = _pack_textures(fbx_path, input_root)
    if not textures:
        return 0
    fixed = 0
    for mat in bpy.data.materials:
        if not mat.use_nodes or mat.node_tree is None:
            continue
        bsdf = next((n for n in mat.node_tree.nodes
                     if n.type == 'BSDF_PRINCIPLED'), None)
        if bsdf is None:
            continue
        base = bsdf.inputs.get('Base Color')
        if base is None:
            continue
        has_valid = False
        if base.is_linked:
            node = base.links[0].from_node
            if node.type == 'TEX_IMAGE' and node.image is not None:
                img_path = Path(bpy.path.abspath(node.image.filepath))
                if img_path.exists():
                    has_valid = True
                else:
                    # broken authoring-machine path — re-find by basename
                    for t in textures:
                        if t.name.lower() == img_path.name.lower():
                            node.image = bpy.data.images.load(str(t), check_existing=True)
                            has_valid = True
                            fixed += 1
                            break
        if not has_valid:
            tex = _guess_texture(mat.name, textures)
            if tex is not None:
                img = bpy.data.images.load(str(tex), check_existing=True)
                node = mat.node_tree.nodes.new('ShaderNodeTexImage')
                node.image = img
                mat.node_tree.links.new(node.outputs['Color'], base)
                fixed += 1
    return fixed


def convert_fbx_to_gltf(fbx_path: Path, output_dir: Path, rename_dict: dict, input_root: Path, output_root: Path):
    """Textured packs export as .gltf + .bin referencing a SHARED per-pack
    texture dir (one atlas copy per pack, deduped by consumers). Packs with
    no Textures dir (animation clips etc.) export as single-file .glb."""
    import os
    output_dir.mkdir(parents=True, exist_ok=True)
    tex_dir_src = _find_texture_dir(fbx_path, input_root)
    separate = tex_dir_src is not None
    out_file = output_dir / (fbx_path.stem + (".gltf" if separate else ".glb"))
    if out_file.exists() and out_file.stat().st_mtime >= fbx_path.stat().st_mtime:
        print(f"SKIP (up to date): {out_file}")
        return

    bpy.ops.wm.read_factory_settings(use_empty=True)

    try:
        bpy.ops.import_scene.fbx(filepath=str(fbx_path))
    except Exception as e:
        print(f"ERROR importing {fbx_path}: {e}")
        return

    if rename_dict:
        n = apply_rename(rename_dict)
        if n:
            print(f"  RENAMED: {n} bones")

    n_mats = fix_materials(fbx_path, input_root)
    if n_mats:
        print(f"  MATERIALS: wired {n_mats} texture(s)")

    try:
        if separate:
            # mirror the raw Textures dir location into the cooked tree and
            # reference it relatively — Blender writes each texture there
            # (same filename → one shared copy per pack).
            tex_dir_out = output_root / tex_dir_src.relative_to(input_root)
            tex_dir_out.mkdir(parents=True, exist_ok=True)
            rel_tex = os.path.relpath(tex_dir_out, output_dir)
            bpy.ops.export_scene.gltf(
                filepath=str(out_file),
                export_format='GLTF_SEPARATE',
                export_texture_dir=rel_tex,
                export_image_format='PNG',
                export_materials='EXPORT',
                export_apply=True,
            )
        else:
            tmp_file = output_dir / (fbx_path.stem + ".tmp.glb")
            bpy.ops.export_scene.gltf(
                filepath=str(tmp_file),
                export_format='GLB',
                export_materials='EXPORT',
                export_apply=True,
            )
            tmp_file.rename(out_file)
        print(f"OK: {fbx_path.name} -> {out_file}")
    except Exception as e:
        print(f"ERROR exporting {fbx_path.name}: {e}")


def main():
    argv = sys.argv
    if "--" in argv:
        argv = argv[argv.index("--") + 1:]
    else:
        print("Usage: blender --background --python convert_fbx_to_gltf.py -- <input_dir> <output_dir> [--rename PRESET]")
        sys.exit(1)

    if len(argv) < 2:
        print("Need at least <input_dir> <output_dir>")
        sys.exit(1)

    input_dir = Path(argv[0])
    output_dir = Path(argv[1])

    rename_dict = {}
    if "--rename" in argv:
        idx = argv.index("--rename")
        if idx + 1 >= len(argv):
            print("--rename requires a preset name")
            sys.exit(1)
        preset = argv[idx + 1]
        if preset not in RENAME_PRESETS:
            print(f"Unknown rename preset: {preset}. Available: {list(RENAME_PRESETS.keys())}")
            sys.exit(1)
        rename_dict = RENAME_PRESETS[preset]
        print(f"Bone rename preset: {preset} ({len(rename_dict)} entries)")

    fbx_files = list(input_dir.rglob("*.fbx")) + list(input_dir.rglob("*.FBX"))
    print(f"Found {len(fbx_files)} FBX files in {input_dir}")

    for i, fbx in enumerate(fbx_files, 1):
        rel = fbx.relative_to(input_dir)
        out_subdir = output_dir / rel.parent
        print(f"[{i}/{len(fbx_files)}] {rel}")
        convert_fbx_to_gltf(fbx, out_subdir, rename_dict, input_dir, output_dir)


if __name__ == "__main__":
    main()
