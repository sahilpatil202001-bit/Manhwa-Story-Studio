"""
True 3D CGI Donghua Stage, Skeletal Acting, 3D Blendshape Lip-Sync & Multi-Camera Director.
Executes inside Portable Blender (`blender.exe -b --python blender_donghua_stage.py -- <job.json>`).

Features:
- Detailed 3D Ancient Murim Pavilion Chamber (lacquered wood floor with reflections, octagonal
  pillars, glowing shoji sliding screens, wooden dais bed, martial-arts scroll shelves, jian sword
  pedestal, warm flickering lanterns, volumetric god-rays, and 3D floating dust/qi motes).
- Rigged 3D Humanoid Character (`.vrm` / `.glb`) with exact quaternion world-space bone solver
  (zero T-pose stiffness — full 3D wounded, waking, scanning, shocked, and enraged martial acting!).
- Real 3D Mesh Shape-Key Lip-Sync (`A`, `I`, `U`, `E`, `O` vowel morphs + `Blink` + `Angry`/`Surprised`)
  driven at 24 FPS from your Hindi script audio!
- 3D Rotating Cyan Nano Hologram Rings & Fiery Crimson Qi Vortex orbiting the protagonist in 3D!
- 6-Angle 3D Cinema Camera Director (35mm–85mm lenses with shallow DOF tracking the 3D Head bone).
"""

from __future__ import annotations

import json
import math
import random
import struct
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import bpy
from mathutils import Matrix, Quaternion, Vector


# ---------------------------------------------------------------------------
# Shader & Geometry Helpers
# ---------------------------------------------------------------------------

def set_bsdf_input(bsdf, names: Tuple[str, ...], value: Any) -> None:
    for n in names:
        if n in bsdf.inputs:
            bsdf.inputs[n].default_value = value
            return


def make_pbr_material(
    name: str,
    base_color: Tuple[float, float, float, float],
    roughness: float = 0.5,
    metallic: float = 0.0,
    emission_color: Optional[Tuple[float, float, float, float]] = None,
    emission_strength: float = 0.0,
    wood_grain: bool = False,
):
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    out.location = (420, 0)
    bsdf = nodes.new("ShaderNodeBsdfPrincipled")
    bsdf.location = (100, 0)
    links.new(bsdf.outputs["BSDF"], out.inputs["Surface"])

    set_bsdf_input(bsdf, ("Base Color",), base_color)
    set_bsdf_input(bsdf, ("Roughness",), roughness)
    set_bsdf_input(bsdf, ("Metallic",), metallic)
    if emission_color is not None and emission_strength > 0.0:
        set_bsdf_input(bsdf, ("Emission", "Emission Color"), emission_color)
        set_bsdf_input(bsdf, ("Emission Strength",), emission_strength)

    if wood_grain:
        tex_coord = nodes.new("ShaderNodeTexCoord")
        tex_coord.location = (-680, 0)
        mapping = nodes.new("ShaderNodeMapping")
        mapping.location = (-480, 0)
        mapping.inputs["Scale"].default_value = (6.0, 24.0, 6.0)
        wave = nodes.new("ShaderNodeTexWave")
        wave.location = (-260, -80)
        wave.inputs["Scale"].default_value = 8.5
        wave.inputs["Distortion"].default_value = 4.2
        wave.inputs["Detail"].default_value = 3.0
        bump = nodes.new("ShaderNodeBump")
        bump.location = (-60, -140)
        bump.inputs["Strength"].default_value = 0.14
        bump.inputs["Distance"].default_value = 0.02

        links.new(tex_coord.outputs["Generated"], mapping.inputs["Vector"])
        links.new(mapping.outputs["Vector"], wave.inputs["Vector"])
        links.new(wave.outputs["Fac"], bump.inputs["Height"])
        links.new(bump.outputs["Normal"], bsdf.inputs["Normal"])

    return mat


def make_emission_material(
    name: str,
    color: Tuple[float, float, float, float],
    strength: float = 5.0,
    blend_additive: bool = False,
):
    mat = bpy.data.materials.new(name=name)
    mat.use_nodes = True
    if blend_additive:
        mat.blend_method = "BLEND"
        if hasattr(mat, "shadow_method"):
            mat.shadow_method = "NONE"
    nodes = mat.node_tree.nodes
    links = mat.node_tree.links
    nodes.clear()

    out = nodes.new("ShaderNodeOutputMaterial")
    em = nodes.new("ShaderNodeEmission")
    em.inputs["Color"].default_value = color
    em.inputs["Strength"].default_value = strength
    links.new(em.outputs["Emission"], out.inputs["Surface"])
    return mat


def add_box(
    name: str,
    location: Tuple[float, float, float],
    scale: Tuple[float, float, float],
    mat,
    rotation: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    parent=None,
):
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=location, rotation=rotation)
    obj = bpy.context.active_object
    obj.name = name
    obj.scale = scale
    if obj.data.materials:
        obj.data.materials[0] = mat
    else:
        obj.data.materials.append(mat)
    if parent is not None:
        obj.parent = parent
    return obj


def add_cylinder(
    name: str,
    location: Tuple[float, float, float],
    radius: float,
    depth: float,
    mat,
    vertices: int = 16,
    rotation: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    parent=None,
):
    bpy.ops.mesh.primitive_cylinder_add(
        vertices=vertices, radius=radius, depth=depth, location=location, rotation=rotation
    )
    obj = bpy.context.active_object
    obj.name = name
    if obj.data.materials:
        obj.data.materials[0] = mat
    else:
        obj.data.materials.append(mat)
    if parent is not None:
        obj.parent = parent
    return obj


# ---------------------------------------------------------------------------
# 1. Build 3D Ancient Murim Pavilion Chamber
# ---------------------------------------------------------------------------

def build_3d_murim_pavilion(front_y_sign: float) -> Dict[str, Any]:
    """
    Construct a rich 3D martial-arts wooden pavilion oriented around `(0, 0, 0)`
    so the wall/shoji screens & props sit behind the protagonist (`-front_y_sign * Y`),
    and the 3D cinema cameras look from `+front_y_sign * Y` toward the character!
    """
    # `back_dir` points behind the character
    back_y = -front_y_sign

    mat_floor = make_pbr_material("Murim_Floor", (0.075, 0.042, 0.026, 1.0), roughness=0.32, wood_grain=True)
    mat_pillar = make_pbr_material("Murim_Pillar", (0.11, 0.035, 0.025, 1.0), roughness=0.45, wood_grain=True)
    mat_wood_dark = make_pbr_material("Murim_DarkWood", (0.055, 0.032, 0.020, 1.0), roughness=0.52, wood_grain=True)
    mat_stone = make_pbr_material("Murim_Stone", (0.14, 0.14, 0.16, 1.0), roughness=0.75)
    mat_shoji_paper = make_pbr_material(
        "Shoji_Paper",
        (0.55, 0.44, 0.32, 1.0),
        roughness=0.85,
        emission_color=(1.0, 0.68, 0.36, 1.0),
        emission_strength=0.42,
    )
    mat_shoji_moon = make_pbr_material(
        "Shoji_MoonWindow",
        (0.38, 0.50, 0.68, 1.0),
        roughness=0.8,
        emission_color=(0.38, 0.64, 1.0, 1.0),
        emission_strength=0.68,
    )
    mat_bed_cloth = make_pbr_material("Murim_Bedding", (0.13, 0.16, 0.26, 1.0), roughness=0.82)
    mat_scroll_gold = make_pbr_material("Scroll_Gold", (0.68, 0.52, 0.22, 1.0), roughness=0.55)
    mat_scroll_jade = make_pbr_material("Scroll_Jade", (0.16, 0.42, 0.36, 1.0), roughness=0.58)
    mat_steel = make_pbr_material("Sword_Steel", (0.82, 0.86, 0.94, 1.0), roughness=0.16, metallic=0.96)
    mat_lantern = make_emission_material("Lantern_Glow", (1.0, 0.58, 0.20, 1.0), strength=7.5)

    # Floor & Ceiling
    add_box("Floor_Planks", (0.0, 0.0, -0.04), (11.0, 11.0, 0.08), mat_floor)
    add_box("Ceiling_Deck", (0.0, 0.0, 3.85), (11.0, 11.0, 0.12), mat_wood_dark)

    # Pillars & Roof Beams
    for px in (-3.6, 3.6):
        for py in (-3.2, 0.0, 3.2):
            add_cylinder(f"Plinth_{px}_{py}", (px, py, 0.08), 0.24, 0.16, mat_stone, vertices=12)
            add_cylinder(f"Pillar_{px}_{py}", (px, py, 1.92), 0.16, 3.65, mat_pillar, vertices=12)
        add_box(f"SideBeam_{px}", (px, 0.0, 3.62), (0.24, 9.0, 0.26), mat_pillar)
    for py in (-3.2, 0.0, 3.2):
        add_box(f"CrossBeam_{py}", (0.0, py, 3.62), (7.6, 0.24, 0.26), mat_pillar)

    # Back Shoji Wall (with glowing warm & moonlit rice-paper screens + wooden lattice)
    wall_y = back_y * 3.35
    add_box("Back_Wainscot", (0.0, wall_y, 0.42), (7.6, 0.10, 0.84), mat_wood_dark)
    # Center moonlit window panel + left/right warm shoji panels
    add_box("Back_Shoji_Center", (0.0, wall_y, 2.05), (2.5, 0.04, 2.45), mat_shoji_moon)
    add_box("Back_Shoji_Left", (-2.45, wall_y, 2.05), (2.3, 0.04, 2.45), mat_shoji_paper)
    add_box("Back_Shoji_Right", (2.45, wall_y, 2.05), (2.3, 0.04, 2.45), mat_shoji_paper)

    # Wooden Shoji Lattice Grid Bars
    lattice_y = wall_y - back_y * 0.035
    for gx in [x * 0.62 for x in range(-5, 6)]:
        add_box(f"Lattice_V_{gx:.2f}", (gx, lattice_y, 2.05), (0.035, 0.04, 2.5), mat_wood_dark)
    for gz in [1.0, 1.42, 1.84, 2.26, 2.68, 3.10]:
        add_box(f"Lattice_H_{gz:.2f}", (0.0, lattice_y, gz), (7.2, 0.04, 0.035), mat_wood_dark)

    # Left & Right Side Shoji Walls
    for sx in (-3.85, 3.85):
        add_box(f"Side_Wainscot_{sx}", (sx, 0.0, 0.42), (0.10, 7.6, 0.84), mat_wood_dark)
        add_box(f"Side_Shoji_{sx}", (sx, 0.0, 2.05), (0.04, 7.2, 2.45), mat_shoji_paper)
        for gy in [y * 0.85 for y in range(-4, 5)]:
            add_box(f"Side_LatV_{sx}_{gy:.1f}", (sx - 0.03 * (1 if sx > 0 else -1), gy, 2.05), (0.04, 0.035, 2.5), mat_wood_dark)

    # Low Wooden Sleeping Dais / Futon behind protagonist (so character stands cleanly on floor in front of it)
    bed_y = back_y * 1.15
    add_box("Sleeping_Dais", (0.0, bed_y, 0.09), (2.15, 1.55, 0.18), mat_wood_dark)
    add_box("Futon_Pad", (0.0, bed_y, 0.21), (1.85, 1.28, 0.07), mat_bed_cloth)
    add_cylinder("Pillow_Roll", (-0.65, bed_y, 0.28), 0.11, 0.58, mat_pillar, rotation=(math.pi / 2, 0, math.pi / 2))

    # 3D Martial Scroll Bookshelf (left background)
    shelf_x, shelf_y = -2.25, back_y * 2.55
    add_box("Shelf_Back", (shelf_x, shelf_y - back_y * 0.18, 1.35), (1.55, 0.05, 2.55), mat_wood_dark)
    for sx_off in (-0.75, 0.75):
        add_box(f"Shelf_Side_{sx_off}", (shelf_x + sx_off, shelf_y, 1.35), (0.06, 0.42, 2.55), mat_wood_dark)
    rng = random.Random(108)
    for sz in (0.35, 0.88, 1.42, 1.96, 2.48):
        add_box(f"Shelf_Plank_{sz}", (shelf_x, shelf_y, sz), (1.52, 0.40, 0.045), mat_pillar)
        # Populate with 3D rolled scrolls & ancient books
        for idx in range(5):
            sc_x = shelf_x - 0.52 + idx * 0.26 + rng.uniform(-0.03, 0.03)
            m_sc = mat_scroll_gold if (idx % 2 == 0) else mat_scroll_jade
            add_cylinder(
                f"Scroll_{sz}_{idx}",
                (sc_x, shelf_y, sz + 0.065),
                0.038,
                0.28,
                m_sc,
                vertices=10,
                rotation=(math.pi / 2, 0.0, rng.uniform(-0.2, 0.2)),
            )

    # 3D Weapon Rack & Murim Jian Sword (right background)
    rack_x, rack_y = 2.15, back_y * 2.35
    add_box("Sword_Table", (rack_x, rack_y, 0.42), (1.25, 0.48, 0.84), mat_wood_dark)
    add_box("Sword_Stand_L", (rack_x - 0.28, rack_y, 0.96), (0.06, 0.14, 0.28), mat_pillar)
    add_box("Sword_Stand_R", (rack_x + 0.28, rack_y, 0.96), (0.06, 0.14, 0.28), mat_pillar)
    add_box("Jian_Blade", (rack_x + 0.06, rack_y, 1.06), (1.05, 0.018, 0.055), mat_steel)
    add_cylinder("Jian_Guard", (rack_x - 0.44, rack_y, 1.06), 0.08, 0.03, mat_scroll_gold, rotation=(0, math.pi / 2, 0))
    add_cylinder("Jian_Grip", (rack_x - 0.58, rack_y, 1.06), 0.025, 0.24, mat_pillar, rotation=(0, math.pi / 2, 0))

    # Hanging Glowing Paper Lanterns + Warm Point Lights
    for lx in (-2.55, 2.55):
        ly = back_y * 1.65
        add_cylinder(f"Lantern_Cord_{lx}", (lx, ly, 3.22), 0.012, 0.85, mat_wood_dark)
        add_cylinder(f"Lantern_Body_{lx}", (lx, ly, 2.68), 0.19, 0.42, mat_lantern, vertices=14)
        bpy.ops.object.light_add(type="POINT", location=(lx, ly, 2.55))
        pt = bpy.context.active_object
        pt.name = f"Lantern_Light_{lx}"
        pt.data.color = (1.0, 0.62, 0.28)
        pt.data.energy = 140.0
        pt.data.shadow_soft_size = 0.35

    # Cinema 3-Point Character Lighting (Moody Donghua Night Key + Cool Rim + Soft Fill)
    bpy.ops.object.light_add(type="AREA", location=(-1.85, front_y_sign * 2.35, 2.35))
    key_l = bpy.context.active_object
    key_l.name = "Char_KeyLight"
    key_l.data.color = (1.0, 0.86, 0.70)
    key_l.data.energy = 115.0
    key_l.data.size = 1.6
    key_dir = Vector((0.0, 0.0, 1.35)) - key_l.location
    key_l.rotation_euler = key_dir.to_track_quat("-Z", "Y").to_euler()

    bpy.ops.object.light_add(type="SPOT", location=(1.25, back_y * 2.25, 2.65))
    rim_l = bpy.context.active_object
    rim_l.name = "Char_MoonRimLight"
    rim_l.data.color = (0.42, 0.72, 1.0)
    rim_l.data.energy = 360.0
    rim_l.data.spot_size = math.radians(58.0)
    rim_dir = Vector((0.0, 0.0, 1.45)) - rim_l.location
    rim_l.rotation_euler = rim_dir.to_track_quat("-Z", "Y").to_euler()

    bpy.ops.object.light_add(type="AREA", location=(1.45, front_y_sign * 2.65, 1.45))
    fill_l = bpy.context.active_object
    fill_l.name = "Char_SoftFill"
    fill_l.data.color = (0.72, 0.82, 1.0)
    fill_l.data.energy = 42.0
    fill_l.data.size = 2.2
    fill_dir = Vector((0.0, 0.0, 1.35)) - fill_l.location
    fill_l.rotation_euler = fill_dir.to_track_quat("-Z", "Y").to_euler()

    # Subtle Volumetric Atmosphere Cube for 3D God-Rays
    bpy.ops.mesh.primitive_cube_add(size=1.0, location=(0.0, 0.0, 1.9))
    vol_cube = bpy.context.active_object
    vol_cube.name = "Atmosphere_Volume"
    vol_cube.scale = (9.5, 9.5, 4.0)
    mat_vol = bpy.data.materials.new(name="Murim_Fog")
    mat_vol.use_nodes = True
    vn = mat_vol.node_tree.nodes
    vl = mat_vol.node_tree.links
    vn.clear()
    v_out = vn.new("ShaderNodeOutputMaterial")
    v_prin = vn.new("ShaderNodeVolumePrincipled")
    v_prin.inputs["Color"].default_value = (0.55, 0.62, 0.75, 1.0)
    v_prin.inputs["Density"].default_value = 0.012
    v_prin.inputs["Anisotropy"].default_value = 0.45
    vl.new(v_prin.outputs["Volume"], v_out.inputs["Volume"])
    vol_cube.data.materials.append(mat_vol)

    # 3D Floating Dust / Golden Qi Motes suspended in true 3D space
    mat_mote = make_emission_material("Dust_Mote_Glow", (1.0, 0.82, 0.48, 1.0), strength=4.2)
    motes = []
    for idx in range(42):
        mx = rng.uniform(-2.6, 2.6)
        my = rng.uniform(-2.2, 2.2)
        mz = rng.uniform(0.25, 2.75)
        rad = rng.uniform(0.006, 0.015)
        bpy.ops.mesh.primitive_ico_sphere_add(subdivisions=1, radius=rad, location=(mx, my, mz))
        m_obj = bpy.context.active_object
        m_obj.name = f"Mote3D_{idx}"
        m_obj.data.materials.append(mat_mote)
        motes.append((m_obj, mx, my, mz, rng.uniform(0.0, 6.28)))

    return {"motes": motes}


# ---------------------------------------------------------------------------
# 2. Build 3D Nano Hologram Rings & Enraged Crimson Qi Vortex
# ---------------------------------------------------------------------------

def build_3d_vfx_props(char_height: float) -> Dict[str, Any]:
    """Build real 3D holographic rings for Nano & 3D crimson-gold Qi rings for Enraged outbursts."""
    bpy.ops.object.empty_add(type="PLAIN_AXES", location=(0.0, 0.0, char_height * 0.72))
    nano_root = bpy.context.active_object
    nano_root.name = "Nano_3D_Hologram_Root"

    mat_nano = make_emission_material("Nano_Cyan_Holo", (0.05, 0.82, 1.0, 1.0), strength=11.0)
    mat_nano_core = make_emission_material("Nano_WhiteCyan_Holo", (0.55, 0.96, 1.0, 1.0), strength=15.0)

    nano_rings = []
    ring_specs = [
        (0.56, 0.007, (0.38, 0.15, 0.0), mat_nano),
        (0.72, 0.005, (-0.45, 0.28, 0.4), mat_nano_core),
        (0.88, 0.006, (0.18, -0.52, 0.9), mat_nano),
    ]
    for idx, (maj_r, min_r, rot, mat) in enumerate(ring_specs):
        bpy.ops.mesh.primitive_torus_add(
            major_radius=maj_r,
            minor_radius=min_r,
            major_segments=48,
            minor_segments=8,
            location=(0.0, 0.0, 0.0),
            rotation=rot,
        )
        r_obj = bpy.context.active_object
        r_obj.name = f"Nano_HoloRing_{idx}"
        r_obj.data.materials.append(mat)
        r_obj.parent = nano_root
        r_obj.location = (0.0, 0.0, 0.0)
        nano_rings.append(r_obj)

    # 8 orbiting 3D data nodes on outer ring
    for n_i in range(8):
        ang = n_i * (2.0 * math.pi / 8.0)
        add_box(
            f"Nano_Node_{n_i}",
            (0.74 * math.cos(ang), 0.74 * math.sin(ang), 0.08 * math.sin(ang * 2)),
            (0.032, 0.032, 0.032),
            mat_nano_core,
            parent=nano_root,
        )

    bpy.ops.object.light_add(type="POINT", location=(0.0, 0.0, char_height * 0.78))
    nano_light = bpy.context.active_object
    nano_light.name = "Nano_Cyan_Light"
    nano_light.data.color = (0.10, 0.85, 1.0)
    nano_light.data.energy = 0.0

    # Enraged Martial Qi Vortex Root
    bpy.ops.object.empty_add(type="PLAIN_AXES", location=(0.0, 0.0, 0.08))
    qi_root = bpy.context.active_object
    qi_root.name = "Crimson_Qi_Vortex_Root"
    mat_qi = make_emission_material("Qi_Crimson_Flame", (1.0, 0.16, 0.04, 1.0), strength=13.0)
    mat_qi_gold = make_emission_material("Qi_Gold_Core", (1.0, 0.55, 0.08, 1.0), strength=16.0)

    qi_rings = []
    for idx, (zr, rad, tilt) in enumerate([(0.05, 0.85, 0.08), (0.55, 0.62, -0.22), (1.05, 0.52, 0.25)]):
        bpy.ops.mesh.primitive_torus_add(
            major_radius=rad,
            minor_radius=0.009,
            major_segments=40,
            minor_segments=8,
            location=(0.0, 0.0, 0.0),
        )
        qr = bpy.context.active_object
        qr.name = f"Qi_Ring_{idx}"
        qr.data.materials.append(mat_qi_gold if idx == 1 else mat_qi)
        qr.parent = qi_root
        qr.location = (0.0, 0.0, zr)
        qr.rotation_euler = (tilt, -tilt * 0.6, 0.0)
        qi_rings.append(qr)

    bpy.ops.object.light_add(type="POINT", location=(0.0, 0.0, 0.85))
    qi_light = bpy.context.active_object
    qi_light.name = "Qi_Crimson_Light"
    qi_light.data.color = (1.0, 0.22, 0.06)
    qi_light.data.energy = 0.0

    return {
        "nano_root": nano_root,
        "nano_rings": nano_rings,
        "nano_light": nano_light,
        "qi_root": qi_root,
        "qi_rings": qi_rings,
        "qi_light": qi_light,
    }


# ---------------------------------------------------------------------------
# 3. Import VRM Character, Fix Materials, Discover Bones & Facial Shape Keys
# ---------------------------------------------------------------------------

BONE_ALIASES = {
    "hips": ("J_Bip_C_Hips", "hips", "Hips", "mixamorig:Hips"),
    "spine": ("J_Bip_C_Spine", "spine", "Spine", "mixamorig:Spine"),
    "chest": ("J_Bip_C_Chest", "J_Bip_C_UpperChest", "chest", "Chest", "mixamorig:Spine2"),
    "neck": ("J_Bip_C_Neck", "neck", "Neck", "mixamorig:Neck"),
    "head": ("J_Bip_C_Head", "head", "Head", "mixamorig:Head"),
    "jaw": ("J_Bip_C_Jaw", "jaw", "Jaw"),
    "l_shoulder": ("J_Bip_L_Shoulder", "leftShoulder", "LeftShoulder"),
    "r_shoulder": ("J_Bip_R_Shoulder", "rightShoulder", "RightShoulder"),
    "l_upper_arm": ("J_Bip_L_UpperArm", "leftUpperArm", "LeftArm", "mixamorig:LeftArm"),
    "l_lower_arm": ("J_Bip_L_LowerArm", "leftLowerArm", "LeftForeArm", "mixamorig:LeftForeArm"),
    "l_hand": ("J_Bip_L_Hand", "leftHand", "LeftHand", "mixamorig:LeftHand"),
    "r_upper_arm": ("J_Bip_R_UpperArm", "rightUpperArm", "RightArm", "mixamorig:RightArm"),
    "r_lower_arm": ("J_Bip_R_LowerArm", "rightLowerArm", "RightForeArm", "mixamorig:RightForeArm"),
    "r_hand": ("J_Bip_R_Hand", "rightHand", "RightHand", "mixamorig:RightHand"),
    "l_upper_leg": ("J_Bip_L_UpperLeg", "leftUpperLeg", "LeftUpLeg"),
    "r_upper_leg": ("J_Bip_R_UpperLeg", "rightUpperLeg", "RightUpLeg"),
    "l_foot": ("J_Bip_L_Foot", "leftFoot", "LeftFoot"),
    "l_toe": ("J_Bip_L_ToeBase", "leftToes", "LeftToeBase"),
}


def parse_vrm_blendshape_map(vrm_path: Path) -> Dict[str, List[Tuple[int, float]]]:
    """
    Parse the binary `.vrm` / `.glb` JSON header (`extensions.VRM.blendShapeMaster`)
    to map semantic facial expressions (`a, i, u, e, o, blink, angry, sorrow, surprised`)
    directly to glTF morph target indices (`target_{index}`).
    """
    mapping: Dict[str, List[Tuple[int, float]]] = {
        "a": [], "i": [], "u": [], "e": [], "o": [],
        "blink": [], "angry": [], "sorrow": [], "surprised": [],
    }
    try:
        raw = vrm_path.read_bytes()
        magic, _ver, _tot = struct.unpack_from("<4sII", raw, 0)
        if magic != b"glTF":
            return mapping
        clen, _ctype = struct.unpack_from("<II", raw, 12)
        gltf_json = json.loads(raw[20 : 20 + clen].decode("utf-8"))

        # VRM 0.x blendShapeMaster
        groups = (
            gltf_json.get("extensions", {})
            .get("VRM", {})
            .get("blendShapeMaster", {})
            .get("blendShapeGroups", [])
        )
        for g in groups:
            g_name = str(g.get("name") or "").strip().lower()
            preset = str(g.get("presetName") or "").strip().lower()
            cat = None
            if preset in ("a", "i", "u", "e", "o", "blink", "angry", "sorrow"):
                cat = preset
            elif g_name in ("surprised", "surprise", "shock"):
                cat = "surprised"
            elif g_name in ("a", "i", "u", "e", "o", "blink", "angry", "sorrow"):
                cat = g_name
            if cat is not None:
                for bind in g.get("binds", []):
                    idx = int(bind.get("index", -1))
                    w = float(bind.get("weight", 100.0)) / 100.0
                    if idx >= 0:
                        mapping[cat].append((idx, w))
    except Exception as exc:
        print(f"[3D Stage] Note reading VRM blendshape header: {exc}", flush=True)
    return mapping


def load_vrm_protagonist(vrm_path: Path) -> Dict[str, Any]:
    vrm_bmap = parse_vrm_blendshape_map(vrm_path)
    bpy.ops.import_scene.gltf(filepath=str(vrm_path))

    armature = None
    meshes = []
    for obj in bpy.data.objects:
        if obj.type == "ARMATURE" and armature is None:
            armature = obj
        elif obj.type == "MESH":
            meshes.append(obj)

    if armature is None:
        raise RuntimeError(f"No Armature found in {vrm_path}")

    # Clean up VRM / glTF materials for EEVEE lighting & transparent VRoid eye/brow/lash overlays
    alpha_keywords = (
        "lash", "brow", "eyeline", "highlight", "eyeextra", "mouth", "hair", "alpha", "line",
    )
    for m_obj in meshes:
        for slot in m_obj.material_slots:
            mat = slot.material
            if not mat:
                continue
            mat.use_backface_culling = False
            mname = mat.name.lower()
            if any(k in mname for k in alpha_keywords):
                mat.blend_method = "HASHED"
                if hasattr(mat, "shadow_method"):
                    mat.shadow_method = "NONE" if "eye" in mname or "brow" in mname else "HASHED"
            if mat.use_nodes and mat.node_tree:
                bsdf = None
                tex_node = None
                for node in mat.node_tree.nodes:
                    if node.type == "BSDF_PRINCIPLED":
                        bsdf = node
                        set_bsdf_input(node, ("Roughness",), 0.76)
                        set_bsdf_input(node, ("Specular", "Specular IOR Level"), 0.08)
                    elif node.type == "TEX_IMAGE":
                        tex_node = node
                # Ensure VRoid overlay textures connect image Alpha -> Principled BSDF Alpha
                if bsdf and tex_node and any(k in mname for k in alpha_keywords):
                    alpha_in = bsdf.inputs.get("Alpha")
                    if alpha_in and not alpha_in.is_linked and "Alpha" in tex_node.outputs:
                        mat.node_tree.links.new(tex_node.outputs["Alpha"], alpha_in)
                # Restyle bright white modern hoodie/pants into Dark Indigo-Slate Murim Martial Tunic!
                if bsdf and ("tops_" in mname or "bottoms_" in mname):
                    bc_in = bsdf.inputs.get("Base Color")
                    if bc_in:
                        if bc_in.is_linked:
                            old_src = bc_in.links[0].from_socket
                            mix = mat.node_tree.nodes.new("ShaderNodeMixRGB")
                            mix.blend_type = "MULTIPLY"
                            mix.inputs["Fac"].default_value = 0.92
                            mix.inputs["Color2"].default_value = (
                                (0.18, 0.20, 0.34, 1.0) if "tops_" in mname else (0.10, 0.11, 0.18, 1.0)
                            )
                            mat.node_tree.links.new(old_src, mix.inputs["Color1"])
                            mat.node_tree.links.new(mix.outputs["Color"], bc_in)
                        else:
                            bc_in.default_value = (0.18, 0.20, 0.34, 1.0)

    # Place feet cleanly on z = 0 floor
    bpy.context.view_layer.update()
    min_z = 999.0
    max_z = -999.0
    for m_obj in meshes:
        for corner in m_obj.bound_box:
            wc = m_obj.matrix_world @ Vector(corner)
            min_z = min(min_z, wc.z)
            max_z = max(max_z, wc.z)
    if min_z < 900.0:
        armature.location.z -= min_z
    bpy.context.view_layer.update()
    char_height = max(1.45, max_z - min_z)

    # Resolve bone mapping
    bone_map: Dict[str, str] = {}
    all_bone_names = set(armature.pose.bones.keys())
    lower_lookup = {bn.lower(): bn for bn in all_bone_names}

    for canonical, aliases in BONE_ALIASES.items():
        for alias in aliases:
            if alias in all_bone_names:
                bone_map[canonical] = alias
                break
            if alias.lower() in lower_lookup:
                bone_map[canonical] = lower_lookup[alias.lower()]
                break

    for pb in armature.pose.bones:
        pb.rotation_mode = "QUATERNION"
        # Tuck away modern hoodie drawstrings & hood so tunic reads as clean martial robe
        if "hoodstring" in pb.name.lower():
            pb.scale = (0.001, 0.001, 0.001)
        elif any(fg in pb.name.lower() for fg in ("index", "middle", "ring", "little")):
            # Subtle natural relaxed 3D finger curl
            pb.rotation_mode = "XYZ"
            pb.rotation_euler = (0.0, 0.0, 0.32 if "_l_" in pb.name.lower() else -0.32)

    # Auto-detect whether character faces +Y or -Y from eye-vs-head (or toe-vs-ankle) vector!
    front_y_sign = 1.0
    if "J_Adj_L_FaceEye" in armature.data.bones and "head" in bone_map:
        head_w = armature.matrix_world @ armature.data.bones[bone_map["head"]].head_local
        eye_w = armature.matrix_world @ armature.data.bones["J_Adj_L_FaceEye"].head_local
        dy = eye_w.y - head_w.y
        if abs(dy) > 0.005:
            front_y_sign = 1.0 if dy > 0 else -1.0
    elif "l_foot" in bone_map and "l_toe" in bone_map:
        foot_w = armature.matrix_world @ armature.data.bones[bone_map["l_foot"]].head_local
        toe_w = armature.matrix_world @ armature.data.bones[bone_map["l_toe"]].head_local
        dy = toe_w.y - foot_w.y
        if abs(dy) > 0.01:
            front_y_sign = 1.0 if dy > 0 else -1.0

    # Auto-discover 3D Facial Shape Keys (both via VRM `target_{idx}` table AND named Shape Keys!)
    viseme_targets: Dict[str, List[Tuple[Any, str]]] = {
        "a": [], "i": [], "u": [], "e": [], "o": [],
        "blink": [], "angry": [], "surprised": [], "sorrow": [],
    }

    for m_obj in meshes:
        skeys = m_obj.data.shape_keys
        if not skeys or not skeys.key_blocks:
            continue
        kb_names = set(skeys.key_blocks.keys())

        # 1) Bind VRM JSON target_{index} mappings first
        for cat, binds in vrm_bmap.items():
            for idx, _weight in binds:
                tname = f"target_{idx}"
                if tname in kb_names:
                    viseme_targets[cat].append((skeys, tname))

        # 2) Fallback for named Shape Keys (e.g. VRM 1.0 / ARKit / VRChat glTF)
        patterns = {
            "a": ("fcl_mth_a", "mth_a", "vrc.v_aa", "mouth_a"),
            "i": ("fcl_mth_i", "mth_i", "vrc.v_ih", "mouth_i"),
            "u": ("fcl_mth_u", "mth_u", "vrc.v_ou", "mouth_u"),
            "e": ("fcl_mth_e", "mth_e", "vrc.v_ee", "mouth_e"),
            "o": ("fcl_mth_o", "mth_o", "vrc.v_oh", "mouth_o"),
            "blink": ("fcl_eye_close", "eye_close", "blink"),
            "angry": ("fcl_all_angry", "angry"),
            "surprised": ("fcl_all_surprised", "surprised"),
            "sorrow": ("fcl_all_sorrow", "sorrow"),
        }
        for kb in skeys.key_blocks:
            kn = kb.name.lower()
            if kn == "basis" or kn.startswith("target_"):
                continue
            for cat, pats in patterns.items():
                if cat == "blink" and (kn.endswith("_l") or kn.endswith("_r")):
                    continue
                if any(kn == p or kn.endswith("_" + p) for p in pats):
                    viseme_targets[cat].append((skeys, kb.name))
                    break

    head_z = char_height * 0.88
    if "head" in bone_map:
        hw = armature.matrix_world @ armature.data.bones[bone_map["head"]].head_local
        head_z = hw.z + 0.06

    print(
        f"[3D Stage] Loaded '{vrm_path.name}': height={char_height:.2f}m, front_y={front_y_sign:+.0f}, "
        f"mapped_bones={len(bone_map)}, shape_keys={{k: len(v) for k, v in viseme_targets.items()}}",
        flush=True,
    )

    return {
        "armature": armature,
        "meshes": meshes,
        "bone_map": bone_map,
        "front_y_sign": front_y_sign,
        "char_height": char_height,
        "head_z": head_z,
        "viseme_targets": viseme_targets,
    }


# ---------------------------------------------------------------------------
# 4. Exact Quaternion World-Direction Bone Pose Solver & 3D Acting Library
# ---------------------------------------------------------------------------

def compute_pose_quats_fast(
    armature,
    bone_map: Dict[str, str],
    targets: List[Tuple[str, Vector, float]],
) -> Dict[str, Quaternion]:
    """
    Pure-mathutils hierarchical world-direction solver (ZERO `view_layer.update()` calls!).
    Computes exact local pose quaternions in microseconds instead of seconds.
    `targets` must be ordered parent-before-child: e.g. spine -> chest -> neck -> head,
    l_upper_arm -> l_lower_arm, r_upper_arm -> r_lower_arm.
    """
    arm_rot = armature.matrix_world.to_3x3()
    # Track world delta rotation `D_bone = W_posed @ B_rest^-1` by actual Blender bone name
    world_deltas: Dict[str, Matrix] = {}
    out_quats: Dict[str, Quaternion] = {}

    for canonical, target_world_dir, blend in targets:
        bname = bone_map.get(canonical)
        if not bname or bname not in armature.data.bones:
            continue
        dbone = armature.data.bones[bname]
        b_rest = arm_rot @ dbone.matrix_local.to_3x3()

        # Walk up parent chain to find nearest posed ancestor's world delta rotation
        d_parent = Matrix.Identity(3)
        p = dbone.parent
        while p is not None:
            if p.name in world_deltas:
                d_parent = world_deltas[p.name]
                break
            p = p.parent

        m_cur = d_parent @ b_rest
        cur_dir = (m_cur @ Vector((0.0, 1.0, 0.0))).normalized()
        tgt_dir = target_world_dir.normalized()

        q_world = cur_dir.rotation_difference(tgt_dir)
        if blend < 1.0:
            q_world = Quaternion((1.0, 0.0, 0.0, 0.0)).slerp(q_world, blend)
        r_world = q_world.to_matrix()

        r_local = m_cur.inverted() @ r_world @ m_cur
        out_quats[bname] = r_local.to_quaternion()

        w_new = r_world @ m_cur
        world_deltas[bname] = w_new @ b_rest.inverted()

    return out_quats


def apply_acting_pose(
    char_info: Dict[str, Any],
    pose_name: str,
    breath_phase: float = 0.0,
    head_yaw: float = 0.0,
    head_pitch: float = 0.0,
    speak_gesture: float = 0.0,
    frame: Optional[int] = None,
) -> None:
    """
    Apply full-body 3D martial-arts / Donghua acting poses using world-space limb vectors
    with zero scene-graph rebuild overhead.
    """
    arm = char_info["armature"]
    bm = char_info["bone_map"]
    f = char_info["front_y_sign"]
    lx = -f   # Character's anatomical LEFT in world X
    rx = f    # Character's anatomical RIGHT in world X

    breath = math.sin(breath_phase)

    if pose_name == "impact_gasp":
        sp_fwd = 0.24 + 0.04 * breath
        ch_fwd = 0.28 + 0.05 * breath
        l_up = Vector((lx * 0.42, f * 0.26, -0.86))
        l_lo = Vector((lx * 0.18, f * 0.78, -0.25))
        r_up = Vector((rx * 0.42, f * 0.26, -0.86))
        r_lo = Vector((rx * 0.18, f * 0.78, -0.25))
    elif pose_name == "wounded_clutch":
        sp_fwd = 0.14 + 0.03 * breath
        ch_fwd = 0.18 + 0.04 * breath
        r_up = Vector((rx * 0.24, f * 0.30, -0.92))
        r_lo = Vector((lx * 0.62, f * 0.55, 0.12))
        l_up = Vector((lx * 0.32, f * 0.45, -0.82))
        l_lo = Vector((lx * 0.05, f * 0.72, 0.52 + 0.10 * speak_gesture))
    elif pose_name == "scanning_guard":
        sp_fwd = 0.06 + 0.02 * breath
        ch_fwd = 0.08 + 0.03 * breath
        l_up = Vector((lx * 0.34, f * 0.15, -0.92))
        l_lo = Vector((lx * 0.20, f * 0.68, 0.18 + 0.08 * speak_gesture))
        r_up = Vector((rx * 0.34, f * 0.10, -0.93))
        r_lo = Vector((rx * 0.22, f * 0.62, 0.10))
    elif pose_name == "nano_shock":
        sp_fwd = -0.06 + 0.02 * breath
        ch_fwd = -0.08 + 0.03 * breath
        l_up = Vector((lx * 0.46, f * 0.22, -0.85))
        l_lo = Vector((lx * 0.28, f * 0.68, 0.32))
        r_up = Vector((rx * 0.46, f * 0.22, -0.85))
        r_lo = Vector((rx * 0.28, f * 0.68, 0.32))
    elif pose_name == "enraged_roar":
        sp_fwd = 0.10 + 0.04 * breath
        ch_fwd = 0.16 + 0.05 * breath
        l_up = Vector((lx * 0.62, -f * 0.12, -0.76))
        l_lo = Vector((lx * 0.35, f * 0.75, 0.38 + 0.12 * speak_gesture))
        r_up = Vector((rx * 0.62, -f * 0.12, -0.76))
        r_lo = Vector((rx * 0.35, f * 0.75, 0.38 + 0.12 * speak_gesture))
    else:
        sp_fwd = 0.04 + 0.02 * breath
        ch_fwd = 0.05 + 0.025 * breath
        l_up = Vector((lx * 0.22, f * 0.06, -0.97))
        l_lo = Vector((lx * 0.16, f * 0.36, -0.92))
        r_up = Vector((rx * 0.22, f * 0.06, -0.97))
        r_lo = Vector((rx * 0.16, f * 0.36, -0.92))

    targets = [
        ("spine", Vector((0.0, f * sp_fwd, 1.0)), 1.0),
        ("chest", Vector((0.0, f * ch_fwd, 1.0)), 1.0),
        ("neck", Vector((lx * head_yaw * 0.35, f * (ch_fwd * 0.5 + head_pitch * 0.4), 1.0)), 1.0),
        ("head", Vector((lx * head_yaw, f * head_pitch, 1.0)), 0.85),
        ("l_upper_arm", l_up, 1.0),
        ("l_lower_arm", l_lo, 1.0),
        ("r_upper_arm", r_up, 1.0),
        ("r_lower_arm", r_lo, 1.0),
    ]
    quats = compute_pose_quats_fast(arm, bm, targets)
    for bname, q in quats.items():
        pb = arm.pose.bones.get(bname)
        if pb is not None:
            pb.rotation_quaternion = q
            if frame is not None:
                pb.keyframe_insert(data_path="rotation_quaternion", frame=frame)


# ---------------------------------------------------------------------------
# 5. Keyframe 3D Lip-Sync Shape Keys, Blinks, VFX Rings & 3D Cinema Cameras
# ---------------------------------------------------------------------------

SHOT_TYPES = [
    "close_face_dolly",     # 75mm emotional portrait lip-sync shot
    "orbit_medium_right",   # 50mm 3D orbit showcasing wooden pavilion & scroll shelves
    "medium_cowboy_left",   # 55mm waist-up acting shot
    "ots_room_wide",        # 36mm wide cinema establishing shot of full 3D room
    "low_hero_dramatic",    # 40mm low-angle power shot
]


def set_shape_group(
    targets: Dict[str, List[Tuple[Any, str]]],
    cat: str,
    val: float,
    frame: int,
) -> None:
    v = float(max(0.0, min(1.0, val)))
    for skeys, kb_name in targets.get(cat, []):
        kb = skeys.key_blocks.get(kb_name)
        if kb is not None:
            kb.value = v
            kb.keyframe_insert(data_path="value", frame=frame)


def build_and_render_3d_movie(job: Dict[str, Any]) -> None:
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    fps = int(job.get("fps", 24))
    width = int(job.get("width", 1280))
    height = int(job.get("height", 720))
    vrm_path = Path(job["vrm_path"])
    out_video = Path(job["raw_video_path"])
    scenes_data: List[Dict[str, Any]] = job["scenes"]

    # Configure EEVEE Cinema Renderer
    scene.render.engine = "BLENDER_EEVEE"
    scene.render.resolution_x = width
    scene.render.resolution_y = height
    scene.render.resolution_percentage = 100
    scene.render.fps = fps

    eevee = scene.eevee
    eevee.taa_render_samples = int(job.get("samples", 16))
    eevee.use_bloom = True
    eevee.bloom_threshold = 0.82
    eevee.bloom_intensity = 0.055
    eevee.bloom_radius = 6.2
    eevee.use_gtao = True
    eevee.gtao_distance = 0.55
    eevee.use_ssr = True
    eevee.use_volumetric_lights = True
    eevee.volumetric_tile_size = "8"
    eevee.volumetric_samples = 24

    if hasattr(scene.view_settings, "view_transform"):
        try:
            scene.view_settings.view_transform = "Filmic"
            scene.view_settings.look = "Medium High Contrast"
        except Exception:
            pass

    # Dark moonlit night world background
    world = bpy.data.worlds.new("MurimNightWorld")
    scene.world = world
    world.use_nodes = True
    bg_node = world.node_tree.nodes.get("Background")
    if bg_node:
        bg_node.inputs["Color"].default_value = (0.015, 0.022, 0.042, 1.0)
        bg_node.inputs["Strength"].default_value = 0.65

    # 1. Load 3D Rigged Protagonist
    char_info = load_vrm_protagonist(vrm_path)
    f_sign = char_info["front_y_sign"]
    char_h = char_info["char_height"]
    head_z = char_info["head_z"]
    v_targets = char_info["viseme_targets"]

    # 2. Build 3D Murim Pavilion Set & 3D VFX Rigs
    stage_info = build_3d_murim_pavilion(front_y_sign=f_sign)
    vfx = build_3d_vfx_props(char_height=char_h)

    # 3. Create 3D Cinema Camera + Focus/Aim Target Empty
    bpy.ops.object.empty_add(type="PLAIN_AXES", location=(0.0, 0.0, head_z - 0.06))
    cam_target = bpy.context.active_object
    cam_target.name = "Cinema_Cam_Target"

    bpy.ops.object.camera_add(location=(0.0, f_sign * 1.65, head_z))
    cam = bpy.context.active_object
    cam.name = "Donghua_3D_Camera"
    scene.camera = cam
    cam.data.clip_start = 0.08
    cam.data.clip_end = 50.0
    cam.data.dof.use_dof = True
    cam.data.dof.focus_object = cam_target
    cam.data.dof.aperture_fstop = 2.8

    track = cam.constraints.new(type="TRACK_TO")
    track.target = cam_target
    track.track_axis = "TRACK_NEGATIVE_Z"
    track.up_axis = "UP_Y"

    # 4. Animate Scene-by-Scene: 3D Camera Cuts, Skeletal Acting, 3D Lip-Sync & 3D VFX!
    cur_frame = 1
    for sc_idx, sc in enumerate(scenes_data):
        visemes: List[Dict[str, float]] = sc["visemes"]
        n_frames = max(1, len(visemes))
        sp_type = sc["speaker_type"]      # "character", "nano", "narrator"
        energy = sc["energy"]             # "impact", "wounded", "enraged", "calm"
        f_start = cur_frame
        f_end = cur_frame + n_frames - 1

        # Choose 3D Pose & 3D Camera Shot for this beat
        if sp_type == "nano":
            pose_name = "nano_shock"
            shot_type = "orbit_360_nano"
        elif energy == "impact":
            pose_name = "impact_gasp"
            shot_type = "close_face_dolly" if (sc_idx % 2 == 0) else "low_hero_dramatic"
        elif energy == "enraged":
            pose_name = "enraged_roar"
            shot_type = "low_hero_dramatic" if (sc_idx % 2 == 0) else "close_face_dolly"
        elif energy == "wounded":
            pose_name = "wounded_clutch"
            shot_type = SHOT_TYPES[sc_idx % 3]
        else:
            pose_name = "scanning_guard"
            shot_type = SHOT_TYPES[(sc_idx + 1) % len(SHOT_TYPES)]

        # Configure 3D Camera start & end keyframes (focused strictly on eye/nose plane `f_sign * 0.08`!)
        face_y = f_sign * 0.08
        if shot_type == "close_face_dolly":
            lens = 72.0
            fstop = 4.5
            tgt_s = Vector((0.0, face_y, head_z - 0.02))
            tgt_e = Vector((0.0, face_y, head_z - 0.01))
            side = -0.22 if (sc_idx % 2 == 0) else 0.22
            pos_s = Vector((side, f_sign * 1.22, head_z + 0.02))
            pos_e = Vector((side * 0.4, f_sign * 0.98, head_z + 0.01))
        elif shot_type == "orbit_medium_right":
            lens = 48.0
            fstop = 5.0
            tgt_s = Vector((0.0, face_y, head_z - 0.16))
            tgt_e = Vector((0.0, face_y, head_z - 0.14))
            pos_s = Vector((-0.65, f_sign * 1.85, head_z - 0.06))
            pos_e = Vector((0.85, f_sign * 1.70, head_z + 0.04))
        elif shot_type == "medium_cowboy_left":
            lens = 54.0
            fstop = 4.8
            tgt_s = Vector((0.0, face_y, head_z - 0.18))
            tgt_e = Vector((0.0, face_y, head_z - 0.12))
            pos_s = Vector((0.75, f_sign * 1.75, head_z - 0.10))
            pos_e = Vector((0.28, f_sign * 1.48, head_z - 0.04))
        elif shot_type == "ots_room_wide":
            lens = 35.0
            fstop = 5.6
            tgt_s = Vector((0.0, face_y, char_h * 0.66))
            tgt_e = Vector((0.0, face_y, char_h * 0.72))
            pos_s = Vector((-1.35, f_sign * 2.85, char_h * 0.92))
            pos_e = Vector((0.65, f_sign * 2.45, char_h * 0.84))
        elif shot_type == "orbit_360_nano":
            lens = 42.0
            fstop = 4.8
            tgt_s = Vector((0.0, face_y, head_z - 0.14))
            tgt_e = Vector((0.0, face_y, head_z - 0.10))
            pos_s = Vector((-1.25, f_sign * 1.65, head_z + 0.08))
            pos_e = Vector((1.25, f_sign * 1.55, head_z - 0.06))
        else:  # low_hero_dramatic
            lens = 38.0
            fstop = 4.8
            tgt_s = Vector((0.0, face_y, head_z - 0.10))
            tgt_e = Vector((0.0, face_y, head_z - 0.05))
            pos_s = Vector((-0.38, f_sign * 1.45, char_h * 0.54))
            pos_e = Vector((0.25, f_sign * 1.18, char_h * 0.62))

        cam.location = pos_s
        cam_target.location = tgt_s
        cam.data.lens = lens
        cam.data.dof.aperture_fstop = fstop
        cam.keyframe_insert(data_path="location", frame=f_start)
        cam_target.keyframe_insert(data_path="location", frame=f_start)
        cam.data.keyframe_insert(data_path="lens", frame=f_start)
        cam.data.dof.keyframe_insert(data_path="aperture_fstop", frame=f_start)

        cam.location = pos_e
        cam_target.location = tgt_e
        cam.data.lens = lens
        cam.data.dof.aperture_fstop = fstop
        cam.keyframe_insert(data_path="location", frame=f_end)
        cam_target.keyframe_insert(data_path="location", frame=f_end)
        cam.data.keyframe_insert(data_path="lens", frame=f_end)
        cam.data.dof.keyframe_insert(data_path="aperture_fstop", frame=f_end)

        # Skeletal Pose Keyframes every 8 frames (~3 times/sec) — ZERO scene.frame_set() overhead!
        pose_step = 8
        for lf in range(0, n_frames, pose_step):
            f_num = f_start + lf
            t_sec = f_num / float(fps)
            v_cur = visemes[min(lf, n_frames - 1)]
            amp = float(v_cur["amp"]) if sp_type == "character" else 0.0

            if pose_name == "scanning_guard":
                yaw = 0.28 * math.sin(t_sec * 1.35 + sc_idx)
                pitch = 0.05 * math.cos(t_sec * 1.1) - 0.06 * amp
            elif pose_name == "enraged_roar":
                yaw = 0.10 * math.sin(t_sec * 2.2)
                pitch = -0.14 - 0.10 * amp
            elif pose_name == "wounded_clutch":
                yaw = 0.12 * math.sin(t_sec * 0.9 + sc_idx)
                pitch = 0.14 - 0.08 * amp
            else:
                yaw = 0.10 * math.sin(t_sec * 0.8 + sc_idx)
                pitch = -0.05 * amp

            breath_speed = 3.2 if energy in ("impact", "wounded", "enraged") else 1.8
            apply_acting_pose(
                char_info,
                pose_name=pose_name,
                breath_phase=t_sec * breath_speed,
                head_yaw=yaw,
                head_pitch=pitch,
                speak_gesture=amp,
                frame=f_num,
            )

        # Frame-by-frame 3D Lip-Sync (`A,I,U,E,O`), Eye-Blink, Emotion & 3D Nano/Qi VFX!
        is_char_speaking = (sp_type == "character")
        is_nano_active = (sp_type == "nano") or ("मालिक" in sc.get("subtitle_text", ""))
        is_qi_active = energy in ("enraged", "impact")

        for lf in range(n_frames):
            f_num = f_start + lf
            t_sec = f_num / float(fps)
            v = visemes[lf]

            # 3D Mouth Visemes
            if is_char_speaking:
                set_shape_group(v_targets, "a", v["a"] * 1.05, f_num)
                set_shape_group(v_targets, "i", v["i"], f_num)
                set_shape_group(v_targets, "u", v["u"], f_num)
                set_shape_group(v_targets, "e", v["e"], f_num)
                set_shape_group(v_targets, "o", v["o"], f_num)
            else:
                # Subtle gasp mouth on Nano shock, otherwise closed
                idle_a = 0.18 if sp_type == "nano" else 0.0
                set_shape_group(v_targets, "a", idle_a, f_num)
                set_shape_group(v_targets, "i", 0.0, f_num)
                set_shape_group(v_targets, "u", 0.0, f_num)
                set_shape_group(v_targets, "e", 0.0, f_num)
                set_shape_group(v_targets, "o", 0.0, f_num)

            # Facial Emotion Shape Keys
            set_shape_group(v_targets, "angry", 0.85 if energy == "enraged" else 0.0, f_num)
            set_shape_group(v_targets, "sorrow", 0.55 if energy == "wounded" else 0.0, f_num)
            set_shape_group(v_targets, "surprised", 0.70 if sp_type == "nano" else 0.0, f_num)

            # Periodic Natural 3D Eyelid Blink (~every 3.4s, 4 frames)
            cyc = (t_sec + sc_idx * 0.73) % 3.4
            blink_val = max(0.0, 1.0 - abs(cyc - 1.25) / 0.085) if (1.16 <= cyc <= 1.34) else 0.0
            set_shape_group(v_targets, "blink", blink_val, f_num)

            # 3D Nano Hologram Rings (orbiting & pulsing with Nano's voice!)
            n_root = vfx["nano_root"]
            n_light = vfx["nano_light"]
            if is_nano_active:
                pulse = 0.88 + 0.28 * float(v["amp"])
                n_root.scale = (pulse, pulse, pulse)
                n_root.rotation_euler = (0.18 * math.sin(t_sec * 2.0), 0.15 * math.cos(t_sec * 1.7), t_sec * 1.85)
                n_light.data.energy = 120.0 + 260.0 * float(v["amp"])
            else:
                n_root.scale = (0.001, 0.001, 0.001)
                n_light.data.energy = 0.0
            if lf % 2 == 0 or lf == 0 or lf == n_frames - 1:
                n_root.keyframe_insert(data_path="scale", frame=f_num)
                n_root.keyframe_insert(data_path="rotation_euler", frame=f_num)
                n_light.data.keyframe_insert(data_path="energy", frame=f_num)

            # 3D Crimson Martial Qi Vortex on Enraged / Impact shots!
            q_root = vfx["qi_root"]
            q_light = vfx["qi_light"]
            if is_qi_active:
                q_scale = 0.92 + 0.25 * float(v["amp"])
                q_root.scale = (q_scale, q_scale, q_scale)
                q_root.rotation_euler = (0.0, 0.0, -t_sec * 3.4)
                q_light.data.energy = 160.0 + 240.0 * float(v["amp"])
            else:
                q_root.scale = (0.001, 0.001, 0.001)
                q_light.data.energy = 0.0
            if lf % 2 == 0 or lf == 0 or lf == n_frames - 1:
                q_root.keyframe_insert(data_path="scale", frame=f_num)
                q_root.keyframe_insert(data_path="rotation_euler", frame=f_num)
                q_light.data.keyframe_insert(data_path="energy", frame=f_num)

        print(
            f"  [3D Shot {sc_idx+1:02d}/{len(scenes_data)}] {sc['scene_id']} | {pose_name:<15} | "
            f"{shot_type:<19} | frames {f_start}..{f_end}",
            flush=True,
        )
        cur_frame = f_end + 1

    total_frames = cur_frame - 1
    scene.frame_start = 1
    scene.frame_end = total_frames

    # Make camera cut keyframes strictly step-interpolated at cut boundaries so cuts don't swoop wildly!
    for obj_anim in (cam, cam_target):
        if obj_anim.animation_data and obj_anim.animation_data.action:
            for fcurve in obj_anim.animation_data.action.fcurves:
                kps = fcurve.keyframe_points
                # Pairwise shots: (0=start0, 1=end0, 2=start1, 3=end1, ...)
                for i, kp in enumerate(kps):
                    if i % 2 == 1:
                        # End of shot -> instant hard cut to next shot's start!
                        kp.interpolation = "CONSTANT"
                    else:
                        kp.interpolation = "LINEAR"

    # Gently drift 3D dust motes upward across the entire movie
    for m_obj, mx, my, mz, ph in stage_info["motes"]:
        m_obj.location = (mx, my, mz)
        m_obj.keyframe_insert(data_path="location", frame=1)
        m_obj.location = (mx + 0.35 * math.sin(ph), my + 0.35 * math.cos(ph), mz + 0.85)
        m_obj.keyframe_insert(data_path="location", frame=total_frames)

    preview_frames: Optional[List[int]] = job.get("preview_frames")
    if preview_frames:
        out_dir = out_video.parent / "_preview_3d"
        out_dir.mkdir(parents=True, exist_ok=True)
        scene.render.image_settings.file_format = "PNG"
        for pf in preview_frames:
            pf_clamped = max(1, min(total_frames, int(pf)))
            scene.frame_set(pf_clamped)
            scene.render.filepath = str(out_dir / f"preview_f{pf_clamped:04d}.png")
            bpy.ops.render.render(write_still=True)
        print(f"[3D Stage] Saved {len(preview_frames)} preview PNGs -> {out_dir}", flush=True)
        return

    # Configure direct H.264 MP4 output from Blender EEVEE
    out_video.parent.mkdir(parents=True, exist_ok=True)
    scene.render.filepath = str(out_video)
    scene.render.image_settings.file_format = "FFMPEG"
    scene.render.ffmpeg.format = "MPEG4"
    scene.render.ffmpeg.codec = "H264"
    scene.render.ffmpeg.constant_rate_factor = "HIGH"
    scene.render.ffmpeg.ffmpeg_preset = "GOOD"

    print(f"[3D Stage] Rendering {total_frames} frames ({total_frames / fps:.1f}s) on EEVEE GPU -> {out_video} ...", flush=True)
    bpy.ops.render.render(animation=True)
    print("[3D Stage] Blender 3D EEVEE Render Complete!", flush=True)


if __name__ == "__main__":
    argv = sys.argv
    job_json_path = Path(argv[argv.index("--") + 1])
    job_payload = json.loads(job_json_path.read_text(encoding="utf-8"))
    build_and_render_3d_movie(job_payload)

