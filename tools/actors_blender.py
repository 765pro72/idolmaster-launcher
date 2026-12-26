"""Blender 4.3 background worker for the user's self-contained, skinned GLB files."""
import json
from pathlib import Path
import struct
import sys

import bpy


def validate_glb(path):
    if path.suffix.lower() != ".glb" or path.stat().st_size > 128 * 1024**2:
        raise ValueError("Expected GLB up to 128 MiB")
    with path.open("rb") as stream:
        magic, version, total, size, chunk = struct.unpack("<4sIII4s", stream.read(20))
        if (magic, version, total, chunk) != (b"glTF", 2, path.stat().st_size, b"JSON") or size > total - 20:
            raise ValueError("Invalid GLB container")
        doc = json.loads(stream.read(size))
    if any("uri" in item for key in ("buffers", "images") for item in doc.get(key, [])):
        raise ValueError("Only embedded buffers and images are supported")
    if not doc.get("skins") or not doc.get("images"):
        raise ValueError("Skin or textures missing")
    return doc


def convert(source, output):
    doc = validate_glb(source)
    if output.exists():
        raise FileExistsError(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.read_factory_settings(use_empty=True)
    result = bpy.ops.import_scene.gltf(filepath=str(source), import_pack_images=True,
                                       merge_vertices=False, bone_heuristic="BLENDER", disable_bone_shape=True)
    if "FINISHED" not in result:
        raise ValueError("GLB import failed")
    scene = bpy.context.scene
    meshes = [o for o in scene.objects if o.type == "MESH" and o.find_armature()]
    if len(meshes) != sum("mesh" in n for n in doc["nodes"]):
        raise ValueError("Every model mesh must have a skin")
    skeletons = [o for o in scene.objects if o.type == "ARMATURE"]
    if len(skeletons) != 1 or not meshes:
        raise ValueError("Expected one armature with at least one mesh")
    rig = skeletons[0]
    rig.animation_data_clear()
    rig.data.pose_position = "REST"
    for bone in rig.pose.bones:
        bone.matrix_basis.identity()
    for obj in meshes:
        if obj.find_armature() != rig or not obj.data.uv_layers:
            raise ValueError("Missing skeleton or UV coordinates on " + obj.name)
        obj.animation_data_clear()
        if obj.data.shape_keys:
            obj.data.shape_keys.animation_data_clear()
            for key in obj.data.shape_keys.key_blocks[1:]:
                key.value = 0
    # ufbx reads the diffuse filename next to the FBX. Keep the original
    # embedded image bytes intact, including alpha, even on Windows paths.
    textures = {}
    roles = {}
    materials = sorted({m for obj in meshes for m in obj.data.materials if m}, key=lambda m: m.name)
    for material in materials:
        if not material.users:
            continue
        tex = next((node for node in material.node_tree.nodes
                    if node.type == "TEX_IMAGE" and node.image), None) if material.use_nodes else None
        if tex is None or not tex.image.packed_file:
            raise ValueError("Missing packed base color: " + material.name)
        img = tex.image
        # The SCSP adapter uses diffuse texture stems to separate the body
        # from the head. Only mark explicit skin/dress materials. A combined
        # head/body atlas must remain a whole model.
        name = material.name.lower()
        role = ("dress_scsp" if "_dress_" in name else
                "scsp_bodyskin" if "_skin_" in name else
                "scsp_hair" if "_hair_" in name else
                "scsp_eye" if name.startswith("m_eye_") else
                "scsp_face" if name in ("m_face", "m_teeth_tongue", "m_mouth_inner") else
                "scsp_detail")
        if img.name in textures:
            if role != roles[img.name] and {role, roles[img.name]} & {"dress_scsp", "scsp_bodyskin"}:
                raise ValueError("Ambiguous body/face texture " + img.name)
            continue
        roles[img.name] = role
        raw = img.packed_file.data
        ext = ".png" if raw.startswith(b"\x89PNG\r\n\x1a\n") else ".jpg" if raw.startswith(b"\xff\xd8") else None
        if ext is None:
            raise ValueError("Use PNG or JPEG base colors")
        dest = output.parent / ("%s_%02d%s" % (role, len(textures), ext))
        dest.write_bytes(raw)
        img.filepath_raw = str(dest)
        textures[img.name] = dest.name
    bpy.ops.object.select_all(action="DESELECT")
    for item in [rig, *meshes]:
        item.select_set(True)
    bpy.context.view_layer.update()
    result = bpy.ops.export_scene.fbx(
        filepath=str(output), use_selection=True, object_types={"ARMATURE", "MESH"}, axis_forward="-Z", axis_up="Y",
        apply_unit_scale=True, apply_scale_options="FBX_SCALE_UNITS", use_mesh_modifiers=False,
        add_leaf_bones=False, bake_anim=False, path_mode="STRIP", embed_textures=False,
        use_custom_props=False, use_armature_deform_only=False, use_tspace=False,
    )
    if "FINISHED" not in result or not output.is_file():
        raise RuntimeError("FBX export failed")
    print("SCSP_EXPORT " + json.dumps(dict(meshes=len(meshes), bones=len(rig.data.bones),
        textures=len(textures), original_meshes=len(doc["meshes"]), bytes=output.stat().st_size)))


if __name__ == "__main__":
    args = sys.argv[sys.argv.index("--") + 1:]
    if not args or len(args) % 2:
        raise SystemExit("Supply pairs of source.glb output.fbx")
    for index in range(0, len(args), 2):
        convert(Path(args[index]).resolve(), Path(args[index + 1]).resolve())
