# asset-server — deferred work

## Cook textures from each pack's MaterialList (deferred, raised 2026-08-17)

**Status:** not started. Worked around downstream in `cascade`.

**Problem.** The FBX→glTF transform assigns the wrong albedo texture to a large
fraction of meshes, inconsistently, and every consuming project has to repair it
itself.

Measured in `POLYGON_Scifi_Space_SourceFiles_v2`, freshly cooked, no patching:

| Mesh | Cook references | Should be |
|---|---|---|
| `SM_Veh_Part_Engine_01` | `PolygonSciFiSpace_Signs_Texture_01_A.png` | `PolygonSciFiSpace_Texture_01_A` |
| `SM_Bld_Wall_01` | `PolygonSciFiSpace_Texture_03_A.png` | `PolygonSciFiSpace_Texture_01_A` |
| `SM_Prop_Crate_01` | `PolygonSciFiSpace_Texture_01_A.png` | correct |
| `SM_SignBorder_Nuclear_01` | `PolygonSciFiSpace_Signs_Texture_01_B.png` | correct |

The failure mode that matters: `Signs_Texture_01_A` is a 1024² signage sheet — a
black field with white door pictograms — so hull geometry whose UVs target the
2048² panel atlas imports near-black with stray glyphs on it. Roughly 80% of
that pack's meshes were affected in the sample the cascade project measured.

**The fix is available and authoritative.** Every Synty pack ships
`MaterialList_<Pack>.txt` at its source root — the mesh → material → texture
mapping exported from the Unity project the UVs were authored in:

```
Prefab Name: SM_Veh_Part_Body_03
    Mesh Name: SM_Veh_Part_Body_03
        Slot: PolygonScifiSpace_Material_01_A (PolygonSciFiSpace_Texture_01_A)
```

828 meshes across 5 distinct textures for the space pack; 1978 across 37 for
`POLYGON_SciFiWorlds`. Slot order is Unity's material-slot order, which matches
glTF primitive order. Slots may also read `Uses custom shader` or
`No Albedo Texture` — those should be left alone rather than guessed at.

**Proposed work**, in `cooker/transforms/fbx_to_glb.py`:

1. Locate the pack's `MaterialList*.txt` (the source directory's capitalisation
   is inconsistent across packs — `SourceFiles`, `Sourcefiles`, `Source Files`).
2. Parse it into `{mesh name: [texture stem per slot]}`.
3. After conversion, point each material's base-color texture at the named
   texture. Note Blender renames meshes to `Mesh`, `Mesh.001`, … — the original
   asset name survives only on the node, so resolve names from nodes (or fall
   back to the file stem for single-mesh files).
4. Copy the `MaterialList*.txt` into the cooked tree so consumers can verify
   without hitting `/raw/`.
5. Log a summary of reassignments per pack; a large count is the signal that the
   underlying converter is guessing.

**Reference implementation exists.** `cascade/tools/patch_gltf_materials.py`
already does exactly this as a post-process over the cooked tree, and
`cascade/tools/fetch_material_lists.py` pulls the lists from `/raw/`. Both are
tested (idempotent, repairs the wrong-atlas case, leaves genuine sign props on
their correct `_01_B` variant). Porting the logic into the cooker would let every
consumer drop its patcher.

**Also worth fixing while in there:** the cooked `.glb` outputs have their
`images`/`textures` arrays stripped, so the material survives but the texture
does not and the mesh imports flat grey. Consumers currently have to avoid
`.glb` entirely and use `.gltf` + `.bin` + textures. Verified on
`SM_Veh_Part_Body_03.glb`: 0 images, 0 textures.

**Third item:** the stray `scale: [0.01, 0.01, 0.01]` root node. Correct for
POLYGON static `SM_*` cooks (centimetre vertices), wrong for any `SK_*` skeletal
cook and for everything in `SIMPLE_*` packs (metre vertices), which land at 1/100
size. A per-pack unit declaration in the cooker would remove another downstream
workaround. Do not use a global raw-coordinate threshold: it gets
`SM_Veh_Sweepo_01` (45 raw, genuinely cm) and `SM_Veh_SpaceStation_01` (89.8 raw,
genuinely metres) wrong in opposite directions.
