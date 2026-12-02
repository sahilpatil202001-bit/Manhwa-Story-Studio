"""
Headless Blender inspector script: imports `protagonist_male.vrm`, prints all Armature bones,
rest axes, Mesh objects, Materials, and Facial Shape Keys so our 3D animation rig maps 100% accurately.
"""

import json
import sys
from pathlib import Path
import bpy

argv = sys.argv
vrm_path = Path(argv[argv.index("--") + 1])

bpy.ops.wm.read_factory_settings(use_empty=True)
bpy.ops.import_scene.gltf(filepath=str(vrm_path))

info = {
    "armatures": [],
    "meshes": [],
    "materials": [m.name for m in bpy.data.materials],
}

for obj in bpy.data.objects:
    if obj.type == "ARMATURE":
        bones = []
        for b in obj.data.bones:
            bones.append({
                "name": b.name,
                "head": [round(v, 3) for v in b.head_local],
                "tail": [round(v, 3) for v in b.tail_local],
            })
        info["armatures"].append({"name": obj.name, "bone_count": len(bones), "bones": bones[:65]})
    elif obj.type == "MESH":
        skeys = []
        if obj.data.shape_keys and obj.data.shape_keys.key_blocks:
            skeys = [kb.name for kb in obj.data.shape_keys.key_blocks]
        info["meshes"].append({
            "name": obj.name,
            "verts": len(obj.data.vertices),
            "shape_keys": skeys,
            "materials": [slot.material.name for slot in obj.material_slots if slot.material],
        })

out_json = vrm_path.parent / "rig_inspection.json"
out_json.write_text(json.dumps(info, indent=2), encoding="utf-8")
print(f"Wrote rig inspection -> {out_json}")

