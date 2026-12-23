"""
core/holo3d.py - Ultra-realistic software 3D holographic stage for the Jarvis HUD.

No GPU, no OpenGL context, no shaders to fail on a VM or remote desktop:
everything is numpy geometry + QPainter, like core/avatar.py and core/globe.py,
but with a real perspective camera, depth-buffered triangle ordering,
key/fill/rim lighting, Blinn-Phong specular, Fresnel edges, volumetric bloom,
gyroscopic rings and a parallax particle field.

The scene is a "quantum core": a displaced organic sphere with a glass-like
holographic shell, three independently spinning gyroscopic rings, an orbital
particle swarm, an energy corona, and a floating holographic reticle. Audio
level and assistant state drive the displacement, rotation speed and glow.

Public API:
    stage = Ultra3DStage()
    stage.step(dt, amp=0.0, speaking=False, state="")
    stage.paint(painter, cx, cy, r, primary, accent, bg)
"""
from __future__ import annotations

import math

import numpy as np
from PyQt6.QtCore import QLineF, QPointF, QRectF, Qt
from PyQt6.QtGui import QBrush, QColor, QPainter, QPen, QPolygonF, QRadialGradient

_TAU = math.tau


def _rgb(col: QColor) -> np.ndarray:
    return np.array([col.red(), col.green(), col.blue()], dtype=np.float32)


def _qcol(arr, alpha: int = 255) -> QColor:
    return QColor(int(max(0, min(255, arr[0]))),
                  int(max(0, min(255, arr[1]))),
                  int(max(0, min(255, arr[2]))),
                  int(max(0, min(255, alpha))))


def _uv_sphere(lat: int = 26, lon: int = 44) -> tuple[np.ndarray, np.ndarray]:
    """Return (verts[N,3], triangles[M,3]) for a unit UV sphere."""
    verts = []
    for i in range(lat + 1):
        theta = math.pi * i / lat
        st, ct = math.sin(theta), math.cos(theta)
        for j in range(lon):
            phi = _TAU * j / lon
            verts.append((st * math.cos(phi), ct, st * math.sin(phi)))
    faces = []
    for i in range(lat):
        for j in range(lon):
            jn = (j + 1) % lon
            a = i * lon + j
            b = i * lon + jn
            c = (i + 1) * lon + j
            d = (i + 1) * lon + jn
            if i > 0:
                faces.append((a, c, b))
            if i < lat - 1:
                faces.append((b, c, d))
    return np.asarray(verts, dtype=np.float32), np.asarray(faces, dtype=np.int32)


def _torus(major: float, minor: float, seg_major: int = 72, seg_minor: int = 12,
           tilt: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> tuple[np.ndarray, np.ndarray]:
    """Return (verts, triangles) of a torus, already tilted."""
    rx, ry, rz = tilt
    verts = []
    for i in range(seg_major):
        u = _TAU * i / seg_major
        cu, su = math.cos(u), math.sin(u)
        for j in range(seg_minor):
            v = _TAU * j / seg_minor
            cv, sv = math.cos(v), math.sin(v)
            x = (major + minor * cv) * cu
            y = minor * sv
            z = (major + minor * cv) * su
            # rotate around X then Y then Z
            y, z = y * math.cos(rx) - z * math.sin(rx), y * math.sin(rx) + z * math.cos(rx)
            x, z = x * math.cos(ry) + z * math.sin(ry), -x * math.sin(ry) + z * math.cos(ry)
            x, y = x * math.cos(rz) - y * math.sin(rz), x * math.sin(rz) + y * math.cos(rz)
            verts.append((x, y, z))
    faces = []
    for i in range(seg_major):
        inext = (i + 1) % seg_major
        for j in range(seg_minor):
            jnext = (j + 1) % seg_minor
            a = i * seg_minor + j
            b = inext * seg_minor + j
            c = i * seg_minor + jnext
            d = inext * seg_minor + jnext
            faces.append((a, c, b))
            faces.append((b, c, d))
    return np.asarray(verts, dtype=np.float32), np.asarray(faces, dtype=np.int32)


def _circle_ring(radius: float, segments: int = 72,
                 tilt: tuple[float, float, float] = (0.0, 0.0, 0.0)) -> np.ndarray:
    """Tilted ring as [segments, 3] points (closed loop)."""
    rx, ry, rz = tilt
    u = np.linspace(0.0, _TAU, segments, endpoint=False)
    v = np.stack((radius * np.cos(u), np.zeros_like(u), radius * np.sin(u)), axis=1)
    y, z = v[:, 1] * math.cos(rx) - v[:, 2] * math.sin(rx), v[:, 1] * math.sin(rx) + v[:, 2] * math.cos(rx)
    x = v[:, 0]
    x2, z2 = x * math.cos(ry) + z * math.sin(ry), -x * math.sin(ry) + z * math.cos(ry)
    x3, y3 = x2 * math.cos(rz) - y * math.sin(rz), x2 * math.sin(rz) + y * math.cos(rz)
    return np.stack((x3, y3, z2), axis=1).astype(np.float32)


def _rotate(v: np.ndarray, yaw: float, pitch: float, roll: float = 0.0) -> np.ndarray:
    cy, sy = math.cos(yaw), math.sin(yaw)
    cp, sp = math.cos(pitch), math.sin(pitch)
    cr, sr = math.cos(roll), math.sin(roll)
    # Yaw around Y
    x = v[:, 0] * cy + v[:, 2] * sy
    z = -v[:, 0] * sy + v[:, 2] * cy
    y = v[:, 1]
    # Pitch around X
    y2 = y * cp - z * sp
    z2 = y * sp + z * cp
    # Roll around Z
    x3 = x * cr - y2 * sr
    y3 = x * sr + y2 * cr
    return np.stack((x3, y3, z2), axis=1)


def project(verts: np.ndarray, cx: float, cy: float, scale: float,
            cam_z: float = 4.2) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Perspective projection. Returns (screen[N,2], depth[N], persp_scale[N])."""
    depth = cam_z - verts[:, 2]
    depth = np.maximum(depth, 0.25)
    f = scale * cam_z / depth
    sx = cx + verts[:, 0] * f
    sy = cy - verts[:, 1] * f
    return np.stack((sx, sy), axis=1), depth, f / scale


class Ultra3DStage:
    """A living, photoreal-ish 3D holographic core. One instance per HUD canvas."""

    def __init__(self) -> None:
        self._t = 0.0
        self._amp = 0.0
        self._energy = 0.0
        self._speaking = False
        self._state = ""
        self._yaw = 0.0
        self._pitch = 0.12

        self._sphere_v, self._sphere_f = _uv_sphere(lat=22, lon=36)
        # Gyro rings are rendered as depth-cued polylines: crisp, glowing, and
        # 10x cheaper than shading 600 tiny torus facets per frame.
        self._rings = [
            (_circle_ring(1.32, 72, (0.32, 0.0, 0.0)), 0.35, 0.11),
            (_circle_ring(1.52, 72, (-0.55, 0.28, 0.0)), -0.22, -0.09),
            (_circle_ring(1.72, 72, (1.12, -0.35, 0.0)), 0.14, 0.05),
        ]

        rng = np.random.default_rng(20261222)
        n = 160
        theta = rng.uniform(0, math.pi, n)
        phi = rng.uniform(0, _TAU, n)
        rad = rng.uniform(1.75, 2.35, n)
        self._particles = np.stack((rad * np.sin(theta) * np.cos(phi),
                                    rad * np.cos(theta) * 0.85,
                                    rad * np.sin(theta) * np.sin(phi)), axis=1).astype(np.float32)
        self._part_speed = rng.uniform(0.15, 0.55, n).astype(np.float32)
        self._part_size = rng.uniform(0.7, 2.6, n).astype(np.float32)

        self._stars = rng.uniform(-1.0, 1.0, (90, 2)).astype(np.float32)
        self._star_phase = rng.uniform(0, _TAU, 90).astype(np.float32)

        self._light_key = np.array([0.55, 0.72, 0.42], dtype=np.float32)
        self._light_key /= np.linalg.norm(self._light_key)
        self._light_rim = np.array([-0.75, 0.15, -0.65], dtype=np.float32)
        self._light_rim /= np.linalg.norm(self._light_rim)

    def step(self, dt: float, amp: float = 0.0, speaking: bool = False, state: str = "") -> None:
        dt = min(0.1, max(0.0, float(dt)))
        self._t += dt
        self._amp += (float(amp) - self._amp) * min(1.0, dt * 12.0)
        self._speaking = speaking
        self._state = state or ""
        target = 0.15 + self._amp * 1.25 + (0.45 if speaking else 0.0)
        if state in ("THINKING", "PROCESSING"):
            target += 0.25
        self._energy += (target - self._energy) * min(1.0, dt * 8.0)
        speed = 0.28 + self._energy * 0.45
        self._yaw += dt * speed
        self._pitch = 0.12 + 0.07 * math.sin(self._t * 0.42)

    def _displaced_sphere(self) -> np.ndarray:
        """Organic pulse displacement + slow travelling waves over the core."""
        v = self._sphere_v
        x, y, z = v[:, 0], v[:, 1], v[:, 2]
        t = self._t
        wave = (0.055 * np.sin(5.0 * x + 3.2 * t) * np.cos(4.0 * y - 2.1 * t)
                + 0.035 * np.sin(7.0 * z + 4.7 * t) * np.sin(3.5 * x + 1.4 * t))
        pulse = 0.06 * self._energy * np.sin(9.0 * y - 8.0 * t)
        r = 0.86 + wave * (0.5 + self._energy) + pulse
        return v * r[:, None]

    def paint(self, p: QPainter, cx: float, cy: float, r: float,
              primary: QColor, accent: QColor, bg: QColor) -> None:
        if r < 12:
            return
        p.save()
        try:
            p.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            self._paint_atmosphere(p, cx, cy, r, primary, accent, bg)
            self._paint_stars(p, cx, cy, r, primary)
            self._paint_rings(p, cx, cy, r, primary, accent, bg)
            self._paint_sphere(p, cx, cy, r, primary, accent, bg)
            self._paint_particles(p, cx, cy, r, primary, accent)
            self._paint_reticle(p, cx, cy, r, primary, accent)
            self._paint_bloom(p, cx, cy, r, primary, accent)
        finally:
            p.restore()

    # ------------------------------------------------------------------ layers

    def _paint_atmosphere(self, p, cx, cy, r, primary, accent, bg):
        # Deep space vignette + volumetric nebula halo behind the core.
        rad = QRadialGradient(QPointF(cx, cy), r * 2.5)
        c0 = QColor(bg)
        c0 = QColor(max(0, c0.red() - 4), max(0, c0.green() - 6), max(0, c0.blue() - 8))
        rad.setColorAt(0.0, QColor(int(c0.red() + primary.red() * 0.10),
                                   int(c0.green() + primary.green() * 0.10),
                                   int(c0.blue() + primary.blue() * 0.14)))
        rad.setColorAt(0.45, QColor(int(c0.red() + accent.red() * 0.04),
                                    int(c0.green() + accent.green() * 0.04),
                                    int(c0.blue() + accent.blue() * 0.06)))
        rad.setColorAt(1.0, c0)
        p.fillRect(QRectF(cx - r * 2.6, cy - r * 2.6, r * 5.2, r * 5.2), QBrush(rad))

        # Concentric holographic energy shells (soft alpha gradients).
        for i, (k, alpha) in enumerate(((1.95, 16), (1.55, 22), (1.18, 28))):
            breathe = 1.0 + 0.025 * math.sin(self._t * 1.6 + i)
            rr = r * k * breathe
            grad = QRadialGradient(QPointF(cx, cy), rr)
            col = accent if i % 2 else primary
            grad.setColorAt(0.0, QColor(col.red(), col.green(), col.blue(), 0))
            grad.setColorAt(0.80, QColor(col.red(), col.green(), col.blue(), 0))
            grad.setColorAt(0.94, QColor(col.red(), col.green(), col.blue(), alpha))
            grad.setColorAt(1.0, QColor(col.red(), col.green(), col.blue(), 0))
            p.setBrush(QBrush(grad))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(cx - rr, cy - rr, rr * 2, rr * 2))

    def _paint_stars(self, p, cx, cy, r, primary):
        t = self._t
        px = _rgb(primary)
        for i, (sx, sy) in enumerate(self._stars):
            x = cx + sx * r * 2.35 + math.sin(t * 0.2 + self._star_phase[i]) * 3.0
            y = cy + sy * r * 2.15 + math.cos(t * 0.17 + self._star_phase[i]) * 3.0
            tw = 0.45 + 0.55 * math.sin(t * 1.8 + self._star_phase[i])
            alpha = int(35 + 95 * tw)
            size = 0.7 + 1.1 * tw
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(_qcol(px, alpha)))
            p.drawEllipse(QRectF(x - size, y - size, size * 2, size * 2))

    def _shade_mesh(self, p, verts, faces, cx, cy, r, primary, accent, bg,
                    alpha_mul=1.0, spec_strength=0.8, fresnel_mul=1.0):
        """Depth-sorted lit triangles with Blinn-Phong + Fresnel rim."""
        rot = _rotate(verts, self._yaw, self._pitch)
        scr, depth, pscale = project(rot, cx, cy, r * 0.62)
        a, b, c = faces[:, 0], faces[:, 1], faces[:, 2]
        va, vb, vc = rot[a], rot[b], rot[c]
        n = np.cross(vb - va, vc - va)
        norm = np.linalg.norm(n, axis=1) + 1e-8
        n /= norm[:, None]

        # Camera looks from +Z; keep front-facing + slightly grazing faces.
        cam_z = np.array([[0.0, 0.0, 1.0]], dtype=np.float32)
        face_dir = (va + vb + vc) / 3.0
        view = cam_z - face_dir
        view /= (np.linalg.norm(view, axis=1, keepdims=True) + 1e-8)
        facing = np.einsum('ij,ij->i', n, view)
        # Front hemisphere only: with a semi-transparent shell, back faces
        # drawn underneath read as big dark patches showing through the
        # front — the main visual defect of the original shading.
        vis = facing > 0.02
        idx = np.nonzero(vis)[0]
        if idx.size == 0:
            return

        # Smooth lighting normals: average the (unit) vertex directions of
        # each face. The displaced sphere is centred on the origin, so a
        # vertex's own direction is its normal — averaging kills the hard
        # flat-facet patches the per-face geometric normal produced (the
        # big black polygons in the middle of the core). Geometric normals
        # still decide visibility culling above.
        vn = rot / (np.linalg.norm(rot, axis=1, keepdims=True) + 1e-8)
        ns = vn[a] + vn[b] + vn[c]
        ns /= (np.linalg.norm(ns, axis=1, keepdims=True) + 1e-8)
        facing_s = np.einsum('ij,ij->i', ns, view)

        key = np.clip(np.einsum('ij,j->i', ns, self._light_key), 0.0, 1.0)
        rim = np.clip(np.einsum('ij,j->i', ns, self._light_rim), 0.0, 1.0)
        half = self._light_key + view
        half /= (np.linalg.norm(half, axis=1, keepdims=True) + 1e-8)
        spec = np.clip(np.einsum('ij,ij->i', ns, half), 0.0, 1.0) ** 18

        fresnel = (1.0 - np.clip(facing_s, 0.0, 1.0)) ** 2.6
        # Holographic scan band travelling vertically through the object.
        yy = face_dir[:, 1]
        scan = np.exp(-((yy - math.sin(self._t * 1.1) * 0.9) ** 2) / 0.018)
        # Latitude interference bands for a digital, glass-like surface.
        bands = 0.88 + 0.12 * np.sin(yy * 34.0 - self._t * 4.5)

        depth_mean = (depth[a] + depth[b] + depth[c]) / 3.0
        fog = np.clip((4.8 - depth_mean) / 2.6, 0.35, 1.0)
        glow = 0.35 + 0.65 * self._energy

        p_col = _rgb(primary)
        a_col = _rgb(accent)
        b_col = _rgb(bg)

        # Base body: lit glass tinted by primary. The ambient floor and the
        # bg lift are what stand between "hologram" and "black holes": faces
        # turned from the key light still get a third of the primary colour.
        diffuse = 0.36 + 0.58 * key + 0.26 * rim
        base = (b_col[None, :] * 0.62
                + p_col[None, :] * (diffuse * bands * fog)[:, None] * 0.90
                + a_col[None, :] * (fresnel * fresnel_mul * glow + scan * 0.55)[:, None] * 0.95
                + np.array([255, 255, 255], dtype=np.float32)[None, :]
                * (spec * spec_strength * fog)[:, None] * 0.75)

        alpha = np.clip((0.66 + 0.38 * fresnel + 0.20 * key + 0.35 * scan)
                        * fog * alpha_mul, 0.0, 1.0)

        # Painter's algorithm: far triangles first. Brushes are cached on a
        # quantised colour so a frame builds a few hundred QBrushes, not one
        # per triangle; the pen is set once, not per triangle. Screen points
        # and colours go through .tolist() once — numpy scalar indexing in
        # the loop cost more than the drawing did.
        order = idx[np.argsort(-depth_mean[idx])]
        p.setPen(Qt.PenStyle.NoPen)
        brush_cache: dict = {}
        pts = scr.tolist()
        cols = base.tolist()
        als = (alpha * 220).astype(int).tolist()
        al_ = a.tolist()
        bl_ = b.tolist()
        cl_ = c.tolist()
        for i in order.tolist():
            bi = cols[i]
            ai = als[i]
            ckey = (int(bi[0]) >> 3, int(bi[1]) >> 3, int(bi[2]) >> 3, ai >> 4)
            br = brush_cache.get(ckey)
            if br is None:
                br = QBrush(_qcol(bi, ai))
                brush_cache[ckey] = br
            p.setBrush(br)
            pa, pb, pc = pts[al_[i]], pts[bl_[i]], pts[cl_[i]]
            p.drawPolygon(QPolygonF([QPointF(pa[0], pa[1]), QPointF(pb[0], pb[1]),
                                     QPointF(pc[0], pc[1])]))

        # Crisp holographic wireframe over the lit shell, depth-cued in 4
        # batched drawLines() calls instead of one pen/line per edge. Edges
        # come from visible faces only — back-side lines showing through the
        # shell read as clutter, the same defect as the dark patches.
        av, bv, cv = a[idx], b[idx], c[idx]
        edges = np.stack((av, bv, bv, cv, cv, av), axis=1).reshape(-1, 2)[::2]
        buckets: dict[int, list] = {}
        for i in edges:
            d = (depth[i[0]] + depth[i[1]]) / 2.0
            tier = int(max(0, min(3, (4.6 - d) / 0.45)))
            buckets.setdefault(tier, []).append(
                QLineF(float(scr[i[0], 0]), float(scr[i[0], 1]),
                       float(scr[i[1], 0]), float(scr[i[1], 1])))
        pen_base = _rgb(accent)
        b_base = _rgb(bg)
        for tier, lines in buckets.items():
            f = 0.06 + tier * 0.11
            col = _qcol(b_base + (pen_base - b_base) * f)
            p.setPen(QPen(col, 0.6))
            p.drawLines(lines)

    def _paint_rings(self, p, cx, cy, r, primary, accent, bg):
        n_rings = len(self._rings)
        for i, (verts, spin, wobble) in enumerate(self._rings):
            yaw = self._yaw * (1.3 + i * 0.45) + spin * self._t * 6.0
            pitch = self._pitch + math.sin(self._t * 0.6 + i) * wobble
            rot = _rotate(verts, yaw, pitch)
            scr, depth, _ = project(rot, cx, cy, r * 0.62)
            col = _rgb(accent if i % 2 == 0 else primary)
            n = len(verts)
            # Split the ring into near/far segments so depth cues read clearly.
            buckets: dict[int, list] = {}
            for k in range(n):
                nxt = (k + 1) % n
                d = (depth[k] + depth[nxt]) / 2.0
                tier = int(max(0, min(3, (4.6 - d) / 0.55)))
                buckets.setdefault(tier, []).append(
                    QLineF(float(scr[k, 0]), float(scr[k, 1]),
                           float(scr[nxt, 0]), float(scr[nxt, 1])))
            for tier, lines in buckets.items():
                alpha = int(45 + tier * 52 + self._energy * 20)
                width = 0.8 + tier * 0.45
                p.setPen(QPen(_qcol(col, alpha), width))
                p.drawLines(lines)

    def _paint_sphere(self, p, cx, cy, r, primary, accent, bg):
        core = self._displaced_sphere()
        self._shade_mesh(p, core, self._sphere_f, cx, cy, r, primary, accent, bg,
                         alpha_mul=1.0, spec_strength=0.9, fresnel_mul=1.2)

        # Inner luminous pupil at the heart of the core.
        rr = r * (0.24 + 0.06 * self._energy)
        grad = QRadialGradient(QPointF(cx, cy), rr)
        grad.setColorAt(0.0, QColor(255, 255, 255, int(120 + 80 * self._energy)))
        grad.setColorAt(0.35, QColor(accent.red(), accent.green(), accent.blue(), 130))
        grad.setColorAt(1.0, QColor(primary.red(), primary.green(), primary.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(grad))
        p.drawEllipse(QRectF(cx - rr, cy - rr, rr * 2, rr * 2))

    def _paint_particles(self, p, cx, cy, r, primary, accent):
        rot = _rotate(self._particles, -self._yaw * 0.55, self._pitch * 0.7)
        scr, depth, pscale = project(rot, cx, cy, r * 0.62)
        p_col, a_col = _rgb(primary), _rgb(accent)
        for i in range(len(self._particles)):
            tw = 0.55 + 0.45 * math.sin(self._t * 3.0 + self._part_speed[i] * 20.0)
            fade = np.clip((4.8 - depth[i]) / 2.0, 0.1, 1.0)
            alpha = int(60 + 150 * tw * fade)
            sz = float(self._part_size[i] * pscale[i] * (0.7 + 0.4 * self._energy))
            col = _qcol(a_col if i % 3 == 0 else p_col, alpha)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(col))
            p.drawEllipse(QRectF(float(scr[i, 0]) - sz, float(scr[i, 1]) - sz,
                                 sz * 2, sz * 2))

    def _paint_reticle(self, p, cx, cy, r, primary, accent):
        t = self._t
        # Segmented bearing scale around the core.
        rr = r * 1.92
        p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 70), 1.0))
        for k in range(72):
            ang = _TAU * k / 72 + t * 0.06
            long_tick = (k % 6 == 0)
            r0 = rr * (0.985 if long_tick else 0.995)
            r1 = rr * (1.035 if long_tick else 1.015)
            p.drawLine(QLineF(cx + math.cos(ang) * r0, cy + math.sin(ang) * r0,
                              cx + math.cos(ang) * r1, cy + math.sin(ang) * r1))
        # Four corner arcs with a radar sweep.
        sweep = (t * 0.9) % _TAU
        for k in range(4):
            span = 0.38
            start = sweep + k * (_TAU / 4)
            p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), 150), 1.6))
            p.drawArc(QRectF(cx - rr, cy - rr, rr * 2, rr * 2),
                      int(math.degrees(start) * 16), int(math.degrees(span) * 16))
        # Horizontal scanner beam reacting to voice.
        scan_y = cy + math.sin(t * 1.3) * r * 1.45
        beam_alpha = int(25 + 60 * self._energy)
        p.setPen(QPen(QColor(primary.red(), primary.green(), primary.blue(), beam_alpha), 1.0))
        p.drawLine(QLineF(cx - r * 1.85, scan_y, cx + r * 1.85, scan_y))

    def _paint_bloom(self, p, cx, cy, r, primary, accent):
        # Soft volumetric halo + four-point lens flare, scaled by energy.
        e = self._energy
        outer = r * (1.35 + 0.15 * e)
        grad = QRadialGradient(QPointF(cx, cy), outer)
        grad.setColorAt(0.0, QColor(accent.red(), accent.green(), accent.blue(), int(18 + 26 * e)))
        grad.setColorAt(0.55, QColor(primary.red(), primary.green(), primary.blue(), int(10 + 14 * e)))
        grad.setColorAt(1.0, QColor(primary.red(), primary.green(), primary.blue(), 0))
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(grad))
        p.drawEllipse(QRectF(cx - outer, cy - outer, outer * 2, outer * 2))

        fl = r * (0.9 + 0.55 * e)
        for dx, dy in ((1, 0), (0, 1)):
            p.setPen(QPen(QColor(accent.red(), accent.green(), accent.blue(), int(35 + 45 * e)), 1.0))
            p.drawLine(QLineF(cx - dx * fl, cy - dy * fl, cx + dx * fl, cy + dy * fl))
