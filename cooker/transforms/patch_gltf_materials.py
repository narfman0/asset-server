"""
Post-cook gltf material patcher.
  1. alphaMode BLEND -> MASK + alphaCutoff 0.5
     Blender's gltf exporter marks foliage materials as BLEND (alpha blending),
     which causes depth-sort artifacts in Godot's Forward+ renderer at isometric
     angles. MASK (alpha testing) is correct for grass, bushes, flowers, etc.
  2. Out-of-bounds texture indices -> clamped to valid range.
     Some materials reference image index N when only N-1 images exist.
  3. Missing baseColorTexture binding.
     When a material has no pbrMetallicRoughness.baseColorTexture but the file
     has exactly one texture (so there is no ambiguity), wire it in. This covers
     cases where Blender exports images but the PBR binding is absent (e.g.
     Lambert/Phong materials that were not fully converted to Principled BSDF).
  4. Error log when materials exist but images is empty.

Usage: python3 patch_gltf_materials.py <cooked_dir>
Idempotent: skips files already patched.
"""
import json
import pathlib
import sys

ALPHA_CUTOFF = 0.5


def patch_file(path: pathlib.Path) -> bool:
    with open(path) as f:
        g = json.load(f)

    images = g.get("images", [])
    textures = g.get("textures", [])
    materials = g.get("materials", [])
    max_idx = max(len(images) - 1, 0)
    changed = False

    # Log error when materials exist but no images were exported.
    if materials and not images:
        print(f"  ERROR: {path.name} has {len(materials)} material(s) but zero images")

    for mat in materials:
        if mat.get("alphaMode") == "BLEND":
            mat["alphaMode"] = "MASK"
            mat.setdefault("alphaCutoff", ALPHA_CUTOFF)
            changed = True

        pbr = mat.setdefault("pbrMetallicRoughness", {})
        bct = pbr.get("baseColorTexture")

        if bct is not None and bct.get("index", 0) > max_idx:
            bct["index"] = max_idx
            changed = True

        # If no baseColorTexture is set but there is exactly one texture in the
        # file, wire it. (Multiple textures => ambiguous, leave for Blender to fix.)
        if bct is None and len(textures) == 1 and len(images) >= 1:
            pbr["baseColorTexture"] = {"index": 0}
            changed = True

    if not changed:
        return False

    with open(path, "w") as f:
        json.dump(g, f, separators=(",", ":"))
    return True


def main():
    if len(sys.argv) < 2:
        print("Usage: patch_gltf_materials.py <cooked_dir>")
        sys.exit(1)
    root = pathlib.Path(sys.argv[1])
    patched = 0
    for gltf in root.rglob("*.gltf"):
        if patch_file(gltf):
            print(f"  patched {gltf.relative_to(root)}")
            patched += 1
    if patched:
        print(f"[patch_gltf_materials] {patched} file(s) patched")


if __name__ == "__main__":
    main()
