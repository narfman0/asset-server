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

# -- Corpus-wide texture index -------------------------------------------------
# Built lazily on first use; cached per input_root for the Blender session
# so the expensive rglob runs exactly once per Blender invocation.
_CORPUS_INDEX = {}


def _build_corpus_index(input_root: Path) -> dict:
    """Map stem_lower to [Path] for every texture in every pack Textures dir."""
    key = str(input_root)
    if key in _CORPUS_INDEX:
        return _CORPUS_INDEX[key]
    index = {}
    for tdir in input_root.rglob("Textures"):
        if not tdir.is_dir():
            continue
        for p in tdir.rglob("*"):
            if p.suffix.lower() in TEXTURE_EXTS and "normal" not in p.stem.lower():
                index.setdefault(p.stem.lower(), []).append(p)
    _CORPUS_INDEX[key] = index
    return index


def _resolve_by_stem(stem: str, pack_textures: list, input_root: Path):
    """Find texture by stem using 4-step cascade.

    1. Pack-local exact stem match.
    2. Pack-local partial (stem is substring of texture stem, min 6 chars).
    3. Corpus-wide exact stem match (alphabetical pick for multiples).
    4. Corpus-wide partial match (alphabetical pick for multiples).
    Returns Path or None.
    """
    sl = stem.lower()

    # Step 1: pack exact
    for t in pack_textures:
        if t.stem.lower() == sl:
            return t

    # Step 2: pack partial (stem is a substring of texture stem)
    if len(sl) >= 6:
        for t in pack_textures:
            if sl in t.stem.lower():
                return t

    # Step 2b: word-overlap (handles rename mismatches like
    #   Building_Window_Emissive -> PolygonScifi_Background_Building_Emissive).
    # Accept when at least 2 significant words (len>=4) overlap.
    if len(sl) >= 6:
        words = {w for w in sl.replace("-", "_").split("_") if len(w) >= 4}
        if len(words) >= 2:
            best_overlap, best_tex = 0, None
            for t in pack_textures:
                t_words = {w for w in t.stem.lower().replace("-", "_").split("_") if len(w) >= 4}
                overlap = len(words & t_words)
                if overlap >= 2 and overlap > best_overlap:
                    best_overlap, best_tex = overlap, t
            if best_tex is not None:
                return best_tex

    corpus = _build_corpus_index(input_root)

    # Step 3: corpus exact
    matches = corpus.get(sl, [])
    if matches:
        if len(matches) == 1:
            return matches[0]
        best = sorted(matches, key=lambda p: str(p))[0]
        print(f"  CORPUS multi-match {stem!r}: {len(matches)} candidates, picking {best.parent.parent.name}/{best.name}")
        return best

    # Step 4: corpus partial
    if len(sl) >= 6:
        all_matches = [p for sk, ps in corpus.items() if sl in sk for p in ps]
        if all_matches:
            best = sorted(all_matches, key=lambda p: str(p))[0]
            if len(all_matches) > 1:
                print(f"  CORPUS partial-multi {stem!r}: {len(all_matches)}, picking {best.parent.parent.name}/{best.name}")
            return best

    return None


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




_MATLIST_CACHE = {}


def _load_material_list(input_root: Path) -> dict:
    """mesh name (lower) -> slot-ordered texture stems, parsed from the pack's
    MaterialList_*.txt. Synty ships one per pack and it is the authoritative
    mesh->material->texture mapping -- FBX material names are Maya lambertN
    noise, so name-guessing can only ever find the shared atlas."""
    key = str(input_root)
    if key in _MATLIST_CACHE:
        return _MATLIST_CACHE[key]
    mapping = {}
    for txt in Path(input_root).rglob("MaterialList_*.txt"):
        mesh = None
        try:
            text = txt.read_text(errors="ignore")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("Mesh Name:"):
                mesh = line.split(":", 1)[1].strip().lower()
                mapping.setdefault(mesh, [])
            elif line.startswith("Slot:") and mesh is not None:
                m = re.match(r"Slot:\s*(\S+)\s*\(([^)]*)\)", line)
                if m:
                    mapping[mesh].append((m.group(1).strip(), m.group(2).strip()))
    _MATLIST_CACHE[key] = mapping
    return mapping


def apply_material_list(fbx_path: Path, input_root: Path) -> int:
    """Wire textures onto material slots per the pack's MaterialList (slot
    order matches the FBX). Runs before the name-guessing fallback; shared
    materials that would need two different textures get split."""
    mapping = _load_material_list(input_root)
    if not mapping:
        return 0
    textures = _pack_textures(fbx_path, input_root)
    if not textures:
        return 0
    by_stem = {t.stem.lower(): t for t in textures}
    assigned = {}
    fixed = 0
    for obj in bpy.data.objects:
        if obj.type != 'MESH':
            continue
        slots = (mapping.get(obj.name.lower())
                 or mapping.get(obj.name.lower().split('.')[0])
                 or mapping.get(obj.data.name.lower())
                 or mapping.get(fbx_path.stem.lower()))
        if not slots:
            continue
        for i, mslot in enumerate(obj.material_slots):
            if i >= len(slots):
                break
            slot_name, paren = slots[i]
            # Candidate texture stems, most authoritative first. Some packs
            # write the texture in the parenthetical; "custom shader" packs
            # name textures after the slot, sometimes with a _Combined bake.
            cands = []
            if paren and 'custom shader' not in paren.lower():
                cands.append(paren)
            cands += [slot_name, slot_name + '_Combined',
                      re.sub(r'_Mat_', '_Texture_', slot_name),
                      re.sub(r'_(\d+_[A-Za-z])$', r'_Texture_\1', slot_name)]
            tex = None
            for c in cands:
                tex = by_stem.get(c.lower())
                if tex is not None:
                    break
            if tex is None:
                continue
            mat = mslot.material
            if mat is None or mat.node_tree is None:
                continue
            if mat in assigned and assigned[mat] != tex:
                mat = mat.copy()
                mslot.material = mat
            bsdf = next((n for n in mat.node_tree.nodes
                         if n.type == 'BSDF_PRINCIPLED'), None)
            if bsdf is None:
                continue
            base = bsdf.inputs.get('Base Color')
            if base is None:
                continue
            img = bpy.data.images.load(str(tex), check_existing=True)
            if base.is_linked and base.links[0].from_node.type == 'TEX_IMAGE':
                base.links[0].from_node.image = img
            else:
                node = mat.node_tree.nodes.new('ShaderNodeTexImage')
                node.image = img
                mat.node_tree.links.new(node.outputs['Color'], base)
            assigned[mat] = tex
            fixed += 1
    return fixed


def fix_materials(fbx_path: Path, input_root: Path) -> int:
    """Attach textures lost in FBX Windows-path import using 4-step resolution.

    Per-material resolution order:
      1. FBX embedded filepath stem -> pack-local exact, pack-local partial,
         corpus exact, corpus partial  (handles Windows paths and .psd -> .png)
      2. Material name -> same 4-step cascade
      3. Material name with leading Polygon_ prefix stripped -> same cascade
      4. _guess_texture() heuristics (SHD prefix, primary atlas fallback)
      5. Log UNRESOLVED and skip -- no unbound/white material emitted
    """
    textures = _pack_textures(fbx_path, input_root)
    fixed = 0
    unresolved = []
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
                    # Windows authoring-machine path that does not exist on Linux.
                    # Re-find by stem so .psd references can map to .png/.tga.
                    tex = _resolve_by_stem(img_path.stem, textures, input_root)
                    if tex is not None:
                        node.image = bpy.data.images.load(str(tex), check_existing=True)
                        has_valid = True
                        fixed += 1
        if not has_valid:
            # No image or still unresolved -- try material name then prefix-stripped hint.
            tex = _resolve_by_stem(mat.name, textures, input_root)
            if tex is None:
                stripped = re.sub(r'(?i)^polygon_', '', mat.name)
                if stripped != mat.name:
                    tex = _resolve_by_stem(stripped, textures, input_root)
            if tex is None:
                tex = _guess_texture(mat.name, textures)
            if tex is not None:
                img = bpy.data.images.load(str(tex), check_existing=True)
                node = mat.node_tree.nodes.new('ShaderNodeTexImage')
                node.image = img
                mat.node_tree.links.new(node.outputs['Color'], base)
                fixed += 1
            else:
                unresolved.append(mat.name)
    for name in unresolved:
        print(f"  UNRESOLVED: {fbx_path.name} material {name!r} -- no texture found in pack or corpus")
    return fixed
def bake_rest_upright(fbx_path: Path) -> bool:
    """Bake the FBX import correction (object-level rotation/scale) into
    skinned character data so the exported bind pose stands upright at
    metre scale. Without this the correction rides on a wrapper node and
    the raw skeleton rest lies flat in centimetres -- any render path
    that falls back toward the rest pose (Godot's far-from-camera
    skinning glitch) shows a giant character on its back.

    Only files with an armature and NO actions qualify: animation packs
    keep bone-local curves relative to the unbaked rest, so baking them
    would desync every clip. Character skins are poseless."""
    from mathutils import Matrix
    arms = [o for o in bpy.data.objects if o.type == 'ARMATURE']
    if not arms:
        return False
    # Animation packs (ANIMATION_* on this server) must keep their node-level
    # correction: their bone-local curves are relative to the unbaked rest.
    # Everything else with an armature is a character/prop skin -- Synty
    # embeds a short preview take in some skins, which we strip below.
    if 'ANIMATION_' in str(fbx_path):
        print("  BAKE SKIPPED: animation pack")
        return False
    # Static-pose actions (Synty skins embed a 1-frame take) are noise --
    # strip them so the bake is unambiguous.
    for a in list(bpy.data.actions):
        bpy.data.actions.remove(a)
    # Joints and mesh data must land in the SAME baked space, or the
    # exporter's inverse bind matrices bridge metres to centimetres and
    # characters render 100x too big. FBX import sometimes leaves skinned
    # mesh objects at identity (placement rides entirely on skinning), so
    # an identity mesh inherits its armature's correction instead.
    def _arm_for(obj):
        for m in obj.modifiers:
            if m.type == 'ARMATURE' and m.object is not None:
                return m.object
        p = obj.parent
        while p is not None:
            if p.type == 'ARMATURE':
                return p
            p = p.parent
        return arms[0]
    arm_world = {a.name: a.matrix_world.copy() for a in arms}
    def _near_identity(m):
        ident = Matrix.Identity(4)
        return all(abs(m[i][j] - ident[i][j]) < 1e-5
                   for i in range(4) for j in range(4))
    meshes = [o for o in bpy.data.objects if o.type == 'MESH']
    mesh_T = {}
    for obj in meshes:
        T = obj.matrix_world.copy()
        if _near_identity(T):
            T = arm_world[_arm_for(obj).name]
        mesh_T[obj.name] = T
    for obj in meshes:
        obj.data.transform(mesh_T[obj.name])
    for arm in arms:
        arm.data.transform(arm_world[arm.name])
    # Zero LOCAL matrices only after every data.transform is done. Setting
    # matrix_world on a child while its parent still carries the correction
    # leaves an inverse-correction local matrix -- and the glTF exporter
    # bakes node transforms into skinned mesh data (glTF ignores TRS on
    # skinned nodes), which would exactly undo the bake.
    for obj in meshes + arms:
        obj.matrix_basis = Matrix.Identity(4)
    return True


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

    n_list = apply_material_list(fbx_path, input_root)
    if n_list:
        print(f"  MATERIAL LIST: wired {n_list} slot(s)")
    n_mats = fix_materials(fbx_path, input_root)
    if n_mats:
        print(f"  MATERIALS: wired {n_mats} texture(s)")

    if bake_rest_upright(fbx_path):
        print("  BAKED: bind pose upright at metre scale")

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
                export_image_format='AUTO',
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
        # Warn if exported glTF has materials but zero images.
        try:
            import json as _json
            with open(str(out_file)) as _jf:
                _g = _json.load(_jf)
            _mats = _g.get("materials") or []
            if _mats and not (_g.get("images") or []):
                print(f"  WARNING: {out_file.name} has {len(_mats)} material(s) but zero images")
        except Exception:
            pass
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
