#!/usr/bin/env python3
"""Build a 3D NASA LRO/LOLA textured Moon sphere in Blender and export GLB.

Two modes:
1. Run with standard Python (``python scripts/build_moon_blender.py``):
   downloads the public-domain NASA CGI Moon Kit (SVS 4720) LROC 4K color and
   LOLA 16-bit elevation maps into ``--cache-dir``, generates projection-tuned
   2K PBR maps (albedo, tangent-space normal map, LOLA hypsometric topography),
   and invokes Blender in background mode to assemble ``assets/moon/moon.blend``
   and export ``assets/moon/moon.glb``.
2. Run inside Blender (``blender --background --python scripts/build_moon_blender.py -- ...``):
   builds the UV sphere (7" = 177.8 mm diameter, exact smooth silhouette),
   attaches the PBR shader, saves ``moon.blend``, exports ``moon.glb``, and
   optionally renders a preview image.
"""
from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

NASA_BASE_URL = "https://svs.gsfc.nasa.gov/vis/a000000/a004700/a004720/"
NASA_COLOR_FILE = "lroc_color_poles_4k.tif"
NASA_DEM_FILE = "ldem_16_uint.tif"

SPHERE_DIAMETER_MM = 177.8  # 7.0 inches
SPHERE_RADIUS_M = (SPHERE_DIAMETER_MM / 2.0) / 1000.0  # 0.0889 m


def _is_blender_env() -> bool:
    try:
        import bpy  # noqa: F401
        return True
    except ImportError:
        return False


def _ensure_nasa_sources(cache_dir: Path) -> tuple[Path, Path]:
    cache_dir.mkdir(parents=True, exist_ok=True)
    color_path = cache_dir / NASA_COLOR_FILE
    dem_path = cache_dir / NASA_DEM_FILE
    for name, dst in ((NASA_COLOR_FILE, color_path), (NASA_DEM_FILE, dem_path)):
        if not dst.is_file():
            print(f"Downloading {NASA_BASE_URL}{name} -> {dst}")
            urllib.request.urlretrieve(NASA_BASE_URL + name, str(dst))
    return color_path, dem_path


def _wrap_sobel_gradients(dem: "np.ndarray") -> tuple["np.ndarray", "np.ndarray"]:
    """Compute wrap-around horizontal (du) and clamped vertical (dv) gradients."""
    import cv2
    import numpy as np

    pad = 2
    wrapped = np.concatenate([dem[:, -pad:], dem, dem[:, :pad]], axis=1)
    gx_full = cv2.Scharr(wrapped, cv2.CV_32F, 1, 0, scale=1.0 / 32.0)
    gy_full = cv2.Scharr(wrapped, cv2.CV_32F, 0, 1, scale=1.0 / 32.0)
    gx = gx_full[:, pad:-pad]
    gy = gy_full[:, pad:-pad]
    return gx, gy


def generate_pbr_maps(
    color_tif: Path,
    dem_tif: Path,
    work_dir: Path,
    out_dir: Path,
    width: int = 2048,
    height: int = 1024,
) -> dict[str, Path]:
    """Generate projection-optimized Moon albedo, normal, and topography maps."""
    import cv2
    import numpy as np

    work_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    color_bgr = cv2.imread(str(color_tif), cv2.IMREAD_COLOR)
    if color_bgr is None:
        raise RuntimeError(f"Failed to read color map: {color_tif}")
    dem_u16 = cv2.imread(str(dem_tif), cv2.IMREAD_UNCHANGED)
    if dem_u16 is None:
        raise RuntimeError(f"Failed to read DEM: {dem_tif}")

    # Normalize 16-bit LOLA elevation to [0, 1] using robust min/max.
    dem_f = dem_u16.astype(np.float32)
    dem_lo = float(np.percentile(dem_f, 0.05))
    dem_hi = float(np.percentile(dem_f, 99.95))
    dem_norm = np.clip((dem_f - dem_lo) / max(dem_hi - dem_lo, 1.0), 0.0, 1.0)

    # 1. Tangent-space normal map computed directly from full-res 16-bit DEM.
    # Multi-scale blend: crisp crater walls + smooth basin slopes.
    gx_fine, gy_fine = _wrap_sobel_gradients(dem_norm)
    dem_med = cv2.GaussianBlur(dem_norm, (0, 0), sigmaX=2.2, borderType=cv2.BORDER_REPLICATE)
    gx_med, gy_med = _wrap_sobel_gradients(dem_med)

    gx = 0.72 * gx_fine + 0.28 * gx_med
    gy = 0.72 * gy_fine + 0.28 * gy_med

    # Latitude metric compensation: longitudinal spacing shrinks as cos(lat).
    h_dem, w_dem = dem_norm.shape
    lat = np.linspace(np.pi / 2.0, -np.pi / 2.0, h_dem, dtype=np.float32)[:, None]
    cos_lat = np.maximum(np.cos(lat), 0.18)
    # Taper normal exaggeration near the extreme poles to avoid pinching artifacts.
    pole_taper = np.clip((np.cos(lat) - 0.03) / 0.15, 0.0, 1.0)

    # Strength tuned so craters cast crisp raking shadows at 640x360 projection.
    strength = 46.0
    du = (gx / cos_lat) * strength * pole_taper
    # Image y grows downward (South), while OpenGL/glTF V grows upward (North).
    dv = (-gy) * strength * pole_taper

    nx = -du
    ny = -dv
    nz = np.ones_like(nx, dtype=np.float32)
    inv_len = 1.0 / np.sqrt(nx * nx + ny * ny + nz * nz + 1e-12)
    nx *= inv_len
    ny *= inv_len
    nz *= inv_len

    # Downsample vector field to target 2K resolution and renormalize.
    nx_2k = cv2.resize(nx, (width, height), interpolation=cv2.INTER_AREA)
    ny_2k = cv2.resize(ny, (width, height), interpolation=cv2.INTER_AREA)
    nz_2k = cv2.resize(nz, (width, height), interpolation=cv2.INTER_AREA)
    inv_len_2k = 1.0 / np.sqrt(nx_2k * nx_2k + ny_2k * ny_2k + nz_2k * nz_2k + 1e-12)
    nx_2k *= inv_len_2k
    ny_2k *= inv_len_2k
    nz_2k *= inv_len_2k

    # OpenGL/glTF tangent-space RGB -> BGR for cv2.imwrite.
    norm_r = np.clip((nx_2k * 0.5 + 0.5) * 255.0, 0, 255).astype(np.uint8)
    norm_g = np.clip((ny_2k * 0.5 + 0.5) * 255.0, 0, 255).astype(np.uint8)
    norm_b = np.clip((nz_2k * 0.5 + 0.5) * 255.0, 0, 255).astype(np.uint8)
    normal_bgr = np.stack([norm_b, norm_g, norm_r], axis=-1)
    normal_path = work_dir / "moon_normal.png"
    cv2.imwrite(str(normal_path), normal_bgr, [cv2.IMWRITE_PNG_COMPRESSION, 6])

    # 2. Projection-tuned high-contrast Albedo map with subtle DEM cavity AO.
    dem_2k = cv2.resize(dem_norm, (width, height), interpolation=cv2.INTER_AREA)
    dem_blur_small = cv2.GaussianBlur(dem_2k, (0, 0), sigmaX=3.0)
    dem_blur_wide = cv2.GaussianBlur(dem_2k, (0, 0), sigmaX=12.0)
    # Positive = ridge/crater rim, negative = crater floor cavity.
    cavity = (dem_2k - dem_blur_small) * 0.6 + (dem_2k - dem_blur_wide) * 0.4
    ao_factor = np.clip(1.0 + cavity * 2.2, 0.72, 1.18)[:, :, None]

    albedo_f = cv2.resize(
        color_bgr.astype(np.float32) / 255.0,
        (width, height),
        interpolation=cv2.INTER_AREA,
    )
    # Stretch NASA's narrow raw dynamic range while preserving mineral hue.
    lum = (
        0.114 * albedo_f[:, :, 0]
        + 0.587 * albedo_f[:, :, 1]
        + 0.299 * albedo_f[:, :, 2]
    )
    p_lo = float(np.percentile(lum, 1.0))
    p_hi = float(np.percentile(lum, 99.6))
    lum_stretched = np.clip((lum - p_lo) / max(p_hi - p_lo, 1e-4), 0.0, 1.0)
    # Gentle S-curve so dark basaltic Maria stand out sharply against highlands.
    lum_curved = np.clip(
        0.10 + 0.88 * (lum_stretched ** 1.15) * (3.0 - 2.0 * (lum_stretched ** 1.15)) * 0.35
        + 0.65 * (0.10 + 0.88 * (lum_stretched ** 1.12)),
        0.04,
        0.99,
    )
    ratio = lum_curved / np.maximum(lum, 1e-3)
    albedo_enh = albedo_f * ratio[:, :, None]

    # Subtle mineral color saturation boost (keeps realistic silver/slate/ochre hues).
    mean_c = albedo_enh.mean(axis=2, keepdims=True)
    albedo_enh = mean_c + (albedo_enh - mean_c) * 1.45

    # Mild unsharp mask + DEM cavity shading so craters read clearly on DLP.
    blurred_alb = cv2.GaussianBlur(albedo_enh, (0, 0), sigmaX=1.4)
    albedo_enh = albedo_enh + 0.35 * (albedo_enh - blurred_alb)
    albedo_enh = np.clip(albedo_enh * ao_factor, 0.0, 1.0)

    albedo_u8 = (albedo_enh * 255.0).astype(np.uint8)
    albedo_path = work_dir / "moon_albedo.jpg"
    cv2.imwrite(str(albedo_path), albedo_u8, [cv2.IMWRITE_JPEG_QUALITY, 94])

    # 3. Scientific LOLA Hypsometric Topography map (saved in assets/moon/ for UI mode).
    topo_u8 = np.clip(dem_2k * 255.0, 0, 255).astype(np.uint8)
    topo_color = cv2.applyColorMap(topo_u8, cv2.COLORMAP_TURBO).astype(np.float32) / 255.0
    # Modulate by subtle hillshade (light from NW) so topography shows craters vividly.
    hillshade = np.clip(0.55 + 0.45 * (0.45 * nx_2k + 0.45 * ny_2k + 0.77 * nz_2k), 0.25, 1.15)
    topo_shaded = np.clip(topo_color * hillshade[:, :, None], 0.0, 1.0)
    topo_path = out_dir / "moon_topography.jpg"
    cv2.imwrite(str(topo_path), (topo_shaded * 255.0).astype(np.uint8), [cv2.IMWRITE_JPEG_QUALITY, 92])

    return {
        "albedo": albedo_path,
        "normal": normal_path,
        "topography": topo_path,
    }


def _build_in_blender(
    albedo_path: Path,
    normal_path: Path,
    blend_out: Path,
    glb_out: Path,
    preview_out: Path | None = None,
) -> None:
    import math
    import bpy

    # Reset to clean empty scene.
    bpy.ops.wm.read_factory_settings(use_empty=True)
    scene = bpy.context.scene

    # World: pure black deep space.
    world = bpy.data.worlds.new("SpaceWorld")
    scene.world = world
    world.use_nodes = True
    bg_node = next((n for n in world.node_tree.nodes if n.type == "BACKGROUND"), None)
    if bg_node is not None:
        bg_node.inputs[0].default_value = (0.0, 0.0, 0.0, 1.0)
        bg_node.inputs[1].default_value = 0.0

    # Create high-resolution UV sphere at exact 7" (177.8 mm) diameter.
    bpy.ops.mesh.primitive_uv_sphere_add(
        segments=128,
        ring_count=64,
        radius=SPHERE_RADIUS_M,
        enter_editmode=False,
        align="WORLD",
        location=(0.0, 0.0, 0.0),
    )
    moon_obj = bpy.context.active_object
    moon_obj.name = "MoonSphere"

    # Rotate mesh so NASA equirectangular u=0.5 (0 deg lon, Near Side: Mare
    # Tranquillitatis, Tycho, Copernicus) faces -Y in Blender (+Z in glTF Y-up).
    moon_obj.rotation_euler = (0.0, 0.0, -math.pi / 2.0)
    bpy.ops.object.transform_apply(location=False, rotation=True, scale=False)

    # Smooth shading across all faces.
    for poly in moon_obj.data.polygons:
        poly.use_smooth = True

    # Build PBR material with NASA LROC Albedo + LOLA 16-bit Tangent Normal Map.
    mat = bpy.data.materials.new(name="Moon_NASA_LRO")
    mat.use_nodes = True
    nt = mat.node_tree
    nodes = nt.nodes
    links = nt.links

    bsdf = next(n for n in nodes if n.type == "BSDF_PRINCIPLED")
    bsdf.inputs["Roughness"].default_value = 0.94
    if "Specular IOR Level" in bsdf.inputs:
        bsdf.inputs["Specular IOR Level"].default_value = 0.04
    elif "Specular" in bsdf.inputs:
        bsdf.inputs["Specular"].default_value = 0.04

    tex_coord = nodes.new("ShaderNodeTexCoord")
    tex_coord.location = (-900, 0)

    albedo_img = bpy.data.images.load(str(albedo_path), check_existing=True)
    albedo_img.colorspace_settings.name = "sRGB"
    tex_albedo = nodes.new("ShaderNodeTexImage")
    tex_albedo.image = albedo_img
    tex_albedo.location = (-550, 220)
    links.new(tex_coord.outputs["UV"], tex_albedo.inputs["Vector"])
    links.new(tex_albedo.outputs["Color"], bsdf.inputs["Base Color"])

    normal_img = bpy.data.images.load(str(normal_path), check_existing=True)
    normal_img.colorspace_settings.name = "Non-Color"
    tex_normal = nodes.new("ShaderNodeTexImage")
    tex_normal.image = normal_img
    tex_normal.location = (-550, -140)
    links.new(tex_coord.outputs["UV"], tex_normal.inputs["Vector"])

    normal_map = nodes.new("ShaderNodeNormalMap")
    normal_map.space = "TANGENT"
    normal_map.inputs["Strength"].default_value = 1.0
    normal_map.location = (-220, -140)
    links.new(tex_normal.outputs["Color"], normal_map.inputs["Color"])
    links.new(normal_map.outputs["Normal"], bsdf.inputs["Normal"])

    moon_obj.data.materials.append(mat)

    # Add dramatic raking Sun light + Studio Camera for opening moon.blend directly.
    sun_data = bpy.data.lights.new(name="MoonSun", type="SUN")
    sun_data.energy = 4.5
    sun_data.angle = math.radians(0.53)
    sun_obj = bpy.data.objects.new(name="MoonSun", object_data=sun_data)
    scene.collection.objects.link(sun_obj)
    # Raking waxing-gibbous sunlight across Near Side craters.
    sun_obj.rotation_euler = (math.radians(65.0), math.radians(15.0), math.radians(-58.0))

    cam_data = bpy.data.cameras.new(name="StudioCamera")
    cam_data.lens = 50.0
    cam_data.clip_start = 0.01
    cam_data.clip_end = 100.0
    cam_obj = bpy.data.objects.new(name="StudioCamera", object_data=cam_data)
    scene.collection.objects.link(cam_obj)
    cam_obj.location = (0.0, -0.34, 0.0)
    cam_obj.rotation_euler = (math.radians(90.0), 0.0, 0.0)
    scene.camera = cam_obj

    # Pack images into the .blend file so it is self-contained.
    bpy.ops.file.pack_all()
    blend_out.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.wm.save_as_mainfile(filepath=str(blend_out))
    print(f"Saved Blender scene: {blend_out}")

    # Export only the MoonSphere mesh to glTF 2.0 binary (.glb) for Three.js.
    bpy.ops.object.select_all(action="DESELECT")
    moon_obj.select_set(True)
    bpy.context.view_layer.objects.active = moon_obj
    glb_out.parent.mkdir(parents=True, exist_ok=True)
    bpy.ops.export_scene.gltf(
        filepath=str(glb_out),
        export_format="GLB",
        use_selection=True,
        export_yup=True,
        export_apply=True,
        export_normals=True,
        export_texcoords=True,
        export_materials="EXPORT",
        export_image_format="AUTO",
    )
    print(f"Exported GLB: {glb_out} ({glb_out.stat().st_size // 1024} KB)")

    # Optional visual verification render using Cycles CPU (fast on a single sphere).
    if preview_out is not None:
        preview_out.parent.mkdir(parents=True, exist_ok=True)
        try:
            scene.render.engine = "CYCLES"
            scene.cycles.device = "CPU"
            scene.cycles.samples = 24
            scene.cycles.use_denoising = True
        except Exception:
            pass
        scene.render.resolution_x = 768
        scene.render.resolution_y = 768
        scene.render.resolution_percentage = 100
        scene.render.image_settings.file_format = "PNG"
        scene.render.filepath = str(preview_out)
        bpy.ops.render.render(write_still=True)
        print(f"Rendered preview: {preview_out}")


def _find_blender() -> str:
    candidates = [
        r"C:\Program Files\Blender Foundation\Blender 5.3\blender.exe",
        r"C:\Program Files\Blender Foundation\Blender 5.1\blender.exe",
        shutil.which("blender") or "",
    ]
    for path in candidates:
        if path and Path(path).is_file():
            return path
    raise FileNotFoundError(
        "Blender executable not found; pass --blender <path-to-blender.exe>"
    )


def main(argv: list[str] | None = None) -> int:
    if argv is None:
        raw = sys.argv[1:]
        if "--" in raw:
            raw = raw[raw.index("--") + 1:]
        argv = raw

    repo_root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description="Build NASA Moon 3D sphere in Blender.")
    parser.add_argument("--cache-dir", type=Path, default=repo_root / "output" / "nasa_moon_cache")
    parser.add_argument("--out-dir", type=Path, default=repo_root / "assets" / "moon")
    parser.add_argument("--blender", type=str, default=None)
    parser.add_argument("--preview", type=Path, default=None)
    parser.add_argument("--albedo", type=Path, default=None)
    parser.add_argument("--normal", type=Path, default=None)
    args = parser.parse_args(argv)

    if _is_blender_env():
        if not args.albedo or not args.normal:
            raise ValueError("--albedo and --normal are required in Blender mode")
        _build_in_blender(
            albedo_path=args.albedo,
            normal_path=args.normal,
            blend_out=args.out_dir / "moon.blend",
            glb_out=args.out_dir / "moon.glb",
            preview_out=args.preview,
        )
        return 0

    color_tif, dem_tif = _ensure_nasa_sources(args.cache_dir)
    maps = generate_pbr_maps(
        color_tif=color_tif,
        dem_tif=dem_tif,
        work_dir=args.cache_dir / "generated_2k",
        out_dir=args.out_dir,
    )
    blender_exe = args.blender or _find_blender()
    cmd = [
        blender_exe,
        "--background",
        "--python",
        str(Path(__file__).resolve()),
        "--",
        "--out-dir",
        str(args.out_dir),
        "--albedo",
        str(maps["albedo"]),
        "--normal",
        str(maps["normal"]),
    ]
    if args.preview is not None:
        cmd.extend(["--preview", str(args.preview)])
    print("Running Blender:", " ".join(cmd))
    subprocess.run(cmd, check=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
