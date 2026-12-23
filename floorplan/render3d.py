"""GLB export and a small software renderer for 3D preview images (no GPU or OpenGL needed)."""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np
import trimesh
from PIL import Image, ImageDraw, ImageFont

from .model3d import Model3D


def _font(size: int):
    """DejaVu Sans ships with matplotlib on every platform and has the ² glyph."""
    import matplotlib

    return ImageFont.truetype(str(Path(matplotlib.get_data_path()) / "fonts" / "ttf" / "DejaVuSans.ttf"), size)

# z-up millimetres -> glTF's y-up metres
TO_GLTF = np.array([[0.001, 0, 0, 0], [0, 0, 0.001, 0], [0, -0.001, 0, 0], [0, 0, 0, 1]], dtype=float)

VIEWS = {
    # name: (azimuth degrees, measured from east, counter-clockwise; elevation degrees)
    "dollhouse": (-50, 48),
    "dollhouse_sw": (-130, 48),
    "dollhouse_ne": (40, 48),
    "dollhouse_nw": (130, 48),
    "top": (-90, 89.5),
    "south": (-90, 18),
}


def export_glb(model: Model3D, path: str | Path, rules: dict | None = None) -> Path:
    """glTF binary. With rules, parts that use a textured material carry the texture (box-mapped UVs)."""
    import io

    from . import materials as MAT

    scene, images = trimesh.Scene(), {}
    for i, p in enumerate(model.parts):
        mesh = p.mesh.copy()
        m = MAT.material(rules, p.material) if rules and p.material else None
        kw = {"name": p.material or p.kind, "baseColorFactor": [c / 255 for c in p.rgba], "doubleSided": True,
              "metallicFactor": float(m.get("metalness", 0.0)) if m else 0.0,
              "roughnessFactor": float(m.get("roughness", 0.8)) if m else (0.15 if p.kind == "glass" else 0.85),
              "alphaMode": "BLEND" if p.rgba[3] < 255 else "OPAQUE"}
        uv = None
        img = MAT.image_bytes(rules, p.material) if m else None
        if img:
            if p.material not in images:
                images[p.material] = Image.open(io.BytesIO(img[0])).convert("RGBA" if img[1] == "image/png" else "RGB")
            mesh.unmerge_vertices()  # one vertex per triangle corner, so each face gets its own UVs
            uv = MAT.box_uv(mesh.triangles, float(m.get("size_mm", 1000)))
            kw["baseColorTexture"] = images[p.material]
            tint = MAT.to_rgb(m["tint"]) if m.get("tint") else (255, 255, 255)
            kw["baseColorFactor"] = [c / 255 for c in tint] + [p.rgba[3] / 255]
        mesh.apply_transform(TO_GLTF)
        mesh.visual = trimesh.visual.TextureVisuals(uv=uv, material=trimesh.visual.material.PBRMaterial(**kw))
        scene.add_geometry(mesh, node_name=f"{i:02d} {p.name}", geom_name=f"{i:02d} {p.name}")
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(scene.export(file_type="glb"))
    return out


def _camera(center, radius, az, el):
    a, e = math.radians(az), math.radians(el)
    d = np.array([math.cos(e) * math.cos(a), math.cos(e) * math.sin(a), math.sin(e)])
    eye = center + d * radius * 4.0
    f = center - eye
    f /= np.linalg.norm(f)
    up = np.array([0.0, 0.0, 1.0]) if el < 89 else np.array([0.0, 1.0, 0.0])
    r = np.cross(f, up)
    r /= np.linalg.norm(r)
    u = np.cross(r, f)
    return eye, r, u, f


def _textures(model: Model3D, rules: dict, eye, f, scale: float) -> dict[int, tuple]:
    """Each textured part's picture, square, no finer than the pixels it lands on (finer ones only sparkle)."""
    import io

    from . import materials as MAT

    out, read = {}, {}
    for i, p in enumerate(model.parts):
        if not p.material or p.kind == "wall_cut" or not len(p.mesh.faces):
            continue
        b = MAT.image_bytes(rules, p.material)
        if b is None:
            continue
        m = MAT.material(rules, p.material)
        size_mm = float(m.get("size_mm", 1000))
        px_per_mm = scale / max(float((p.mesh.bounds.mean(axis=0) - eye) @ f), 1.0)
        n = int(np.clip(2 ** round(math.log2(max(size_mm * px_per_mm, 1))), 1, 512))
        key = (p.material, n)
        if key not in read:
            pic = np.asarray(Image.open(io.BytesIO(b[0])).convert("RGB").resize((n, n), Image.BOX), float)
            read[key] = pic * (np.array(MAT.to_rgb(m["tint"])) / 255 if m.get("tint") else 1.0)
        out[i] = (read[key], size_mm)
    return out


def render_png(model: Model3D, path: str | Path, view: str = "dollhouse", size=(1200, 900), title: str | None = None,
               labels: bool = True, ss: int = 2, rules: dict | None = None) -> Path:
    """rules: with them, textured materials show their texture (planks, tiles), as in the viewer; without, their average colour."""
    if view not in VIEWS:
        raise ValueError(f"view must be one of {sorted(VIEWS)}")
    W, H = size[0] * ss, size[1] * ss
    tris, cols, keys, alpha_mask = [], [], [], []
    for pi, p in enumerate(model.parts):
        t = p.mesh.triangles
        n = p.mesh.face_normals
        cls = np.argmax(np.abs(n), axis=1) * 2 + (n[np.arange(len(n)), np.argmax(np.abs(n), axis=1)] > 0)
        tris.append(t)
        cols.append(np.tile(np.array(p.rgba, float), (len(t), 1)))
        keys.append(pi * 8 + cls)
        alpha_mask.append(np.full(len(t), p.rgba[3] < 255))
    T = np.concatenate(tris)
    C = np.concatenate(cols)
    K = np.concatenate(keys)
    A = np.concatenate(alpha_mask)

    lo, hi = model.bounds
    center = (lo + hi) / 2
    radius = float(np.linalg.norm(hi - lo) / 2)
    eye, r, u, f = _camera(center, radius, *VIEWS[view])

    # shading: soft key light from the camera's upper left, double-sided
    N = np.cross(T[:, 1] - T[:, 0], T[:, 2] - T[:, 0])
    N /= np.linalg.norm(N, axis=1, keepdims=True) + 1e-12
    light = -f * 0.6 + u * 0.6 - r * 0.5
    light /= np.linalg.norm(light)
    sky = np.array([0.0, 0.0, 1.0])
    shade = 0.58 + 0.27 * np.abs(N @ light) + 0.15 * np.abs(N @ sky)
    C[:, :3] = np.clip(C[:, :3] * shade[:, None], 0, 255)
    part = np.concatenate([np.full(len(p.mesh.triangles), i) for i, p in enumerate(model.parts)])
    axis = np.abs(N).argmax(axis=1)  # the side a triangle is flattest to: how its texture is laid (as in the viewer)

    rel = T - eye
    cx, cy, cz = rel @ r, rel @ u, rel @ f
    sx, sy = cx / cz, cy / cz
    mx0, mx1, my0, my1 = sx.min(), sx.max(), sy.min(), sy.max()
    margin = 0.06
    scale = min(W * (1 - 2 * margin) / (mx1 - mx0), H * (1 - 2 * margin) / (my1 - my0))
    ox = W / 2 - scale * (mx0 + mx1) / 2
    oy = H / 2 + scale * (my0 + my1) / 2
    X = ox + scale * sx
    Y = oy - scale * sy

    tex = _textures(model, rules, eye, f, scale) if rules else {}

    zbuf = np.full((H, W), np.inf)
    img = np.full((H, W, 3), 255.0)
    kbuf = np.full((H, W), -1, dtype=np.int64)

    def raster(i, blend: bool):
        x, y, z = X[i], Y[i], cz[i]
        x0, x1 = max(int(math.floor(x.min())), 0), min(int(math.ceil(x.max())), W - 1)
        y0, y1 = max(int(math.floor(y.min())), 0), min(int(math.ceil(y.max())), H - 1)
        if x0 > x1 or y0 > y1:
            return
        gy, gx = np.mgrid[y0:y1 + 1, x0:x1 + 1] + 0.5
        area = (x[1] - x[0]) * (y[2] - y[0]) - (x[2] - x[0]) * (y[1] - y[0])
        if abs(area) < 1e-9:
            return
        w0 = ((x[1] - gx) * (y[2] - gy) - (x[2] - gx) * (y[1] - gy)) / area
        w1 = ((x[2] - gx) * (y[0] - gy) - (x[0] - gx) * (y[2] - gy)) / area
        w2 = 1 - w0 - w1
        inside = (w0 >= -2e-3) & (w1 >= -2e-3) & (w2 >= -2e-3)
        if not inside.any():
            return
        depth = 1.0 / (w0 / z[0] + w1 / z[1] + w2 / z[2])
        zb = zbuf[y0:y1 + 1, x0:x1 + 1]
        hit = inside & (depth < zb - 1e-3)
        colour = C[i, :3]
        if part[i] in tex and np.count_nonzero(hit) > 24:  # (a speck keeps the average colour) the point of the surface behind each pixel, and the texture there
            pic, size_mm = tex[part[i]]
            d = depth[hit][:, None]
            at = d * (w0[hit][:, None] * T[i, 0] / z[0] + w1[hit][:, None] * T[i, 1] / z[1] + w2[hit][:, None] * T[i, 2] / z[2])
            u_, v_ = (at[:, 1] if axis[i] == 0 else at[:, 0]), (at[:, 1] if axis[i] == 2 else at[:, 2])
            n_ = len(pic)
            colour = np.clip(pic[(-v_ / size_mm * n_).astype(int) % n_, (u_ / size_mm * n_).astype(int) % n_] * shade[i], 0, 255)
        if blend:
            a = C[i, 3] / 255
            img[y0:y1 + 1, x0:x1 + 1][hit] = img[y0:y1 + 1, x0:x1 + 1][hit] * (1 - a) + colour * a
            return
        zb[hit] = depth[hit]
        img[y0:y1 + 1, x0:x1 + 1][hit] = colour
        kbuf[y0:y1 + 1, x0:x1 + 1][hit] = K[i]

    for i in np.where(~A)[0]:
        raster(i, False)
    # crisp edges where surface or part changes
    edge = np.zeros((H, W), bool)
    edge[:, 1:] |= kbuf[:, 1:] != kbuf[:, :-1]
    edge[1:, :] |= kbuf[1:, :] != kbuf[:-1, :]
    img[edge] *= 0.55
    for i in np.where(A)[0]:
        raster(i, True)

    out = Image.fromarray(img.astype(np.uint8)).resize(size, Image.LANCZOS)

    draw = ImageDraw.Draw(out)
    if labels:
        font = _font(15)
        small = _font(12)
        show = model.label_storey()
        for room in model.rooms:
            if room.get("storey", 0) != show:
                continue
            p = np.array([room["x"], room["y"], room.get("z", 0.0) + 30.0])
            d = p - eye
            z = d @ f
            px = (ox + scale * (d @ r) / z) / ss
            py = (oy - scale * (d @ u) / z) / ss
            zi = zbuf[min(max(int(py * ss), 0), H - 1), min(max(int(px * ss), 0), W - 1)]
            if z > zi + radius * 0.02:  # hidden behind a wall
                continue
            for txt, fnt, dy in ((room["name"].upper(), font, -9), (f"{room['area_m2']:.1f} m²", small, 9)):
                box_ = draw.textbbox((0, 0), txt, font=fnt)
                w, h = box_[2] - box_[0], box_[3] - box_[1]
                draw.text((px - w / 2, py + dy - h / 2), txt, fill=(30, 30, 30), font=fnt, stroke_width=2, stroke_fill=(255, 255, 255))
    if title:
        draw.text((16, 12), title, fill=(20, 20, 20), font=_font(20))

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    out.save(p)
    return p
