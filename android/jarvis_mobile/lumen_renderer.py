"""GPU-driven LUMEN field for the standalone Android interface.

The fragment shader combines a spatial light field with ray-marched 3D
signed-distance geometry. It renders procedural 3D forms without polygon meshes.
"""
from __future__ import annotations

from kivy.clock import Clock
from kivy.graphics import Color, Rectangle, RenderContext
from kivy.uix.widget import Widget


_FRAGMENT_SHADER = r"""
$HEADER$
uniform vec2 u_resolution;
uniform float u_time;
uniform vec3 u_accent;
uniform float u_energy;
uniform vec2 u_focus;

float lineGlow(float distanceToLine, float width) {
    return exp(-abs(distanceToLine) / max(width, 0.0005));
}

float sdSphere(vec3 p, float radius) {
    return length(p) - radius;
}


float sdTorus(vec3 p, vec2 torus) {
    return length(vec2(length(p.xz) - torus.x, p.y)) - torus.y;
}

vec3 rotateX(vec3 p, float angle) {
    float s = sin(angle);
    float c = cos(angle);
    return vec3(p.x, c * p.y - s * p.z, s * p.y + c * p.z);
}

vec3 rotateY(vec3 p, float angle) {
    float s = sin(angle);
    float c = cos(angle);
    return vec3(c * p.x + s * p.z, p.y, -s * p.x + c * p.z);
}

vec3 rotateZ(vec3 p, float angle) {
    float s = sin(angle);
    float c = cos(angle);
    return vec3(c * p.x - s * p.y, s * p.x + c * p.y, p.z);
}

vec2 lumenScene(vec3 p, float time) {
    vec3 a = rotateX(rotateY(p, time * 0.24), 0.88 + sin(time * 0.17) * 0.12);
    vec3 b = rotateZ(rotateY(p, -time * 0.19), 1.12);
    float ringA = sdTorus(a, vec2(0.62, 0.026));
    float ringB = sdTorus(b, vec2(0.48, 0.018));
    float core = sdSphere(p, 0.17);
    vec2 result = vec2(ringA, 1.0);
    if (ringB < result.x) result = vec2(ringB, 2.0);
    if (core < result.x) result = vec2(core, 3.0);
    return result;
}

vec3 lumenNormal(vec3 p, float time) {
    float epsilon = 0.004;
    vec3 gradient = vec3(
        lumenScene(p + vec3(epsilon, 0.0, 0.0), time).x
            - lumenScene(p - vec3(epsilon, 0.0, 0.0), time).x,
        lumenScene(p + vec3(0.0, epsilon, 0.0), time).x
            - lumenScene(p - vec3(0.0, epsilon, 0.0), time).x,
        lumenScene(p + vec3(0.0, 0.0, epsilon), time).x
            - lumenScene(p - vec3(0.0, 0.0, epsilon), time).x
    );
    return normalize(gradient);
}

vec2 raymarchLumen(vec2 uv, float time, float aspect) {
    vec2 screen = (uv - vec2(0.5)) * vec2(aspect, 1.0);
    vec3 origin = vec3(0.0, 0.0, 2.85);
    vec3 direction = normalize(vec3(screen * 1.48, -1.85));
    float travel = 0.0;
    float material = 0.0;
    float hit = 0.0;
    vec3 position = origin;
    for (int step = 0; step < 20; step++) {
        position = origin + direction * travel;
        vec2 sampleData = lumenScene(position, time);
        if (sampleData.x < 0.006) {
            material = sampleData.y;
            hit = 1.0;
            break;
        }
        travel += max(sampleData.x * 0.82, 0.012);
        if (travel > 5.5) break;
    }
    float edgeLight = 0.0;
    // Surface normals require six additional SDF evaluations. Only calculate
    // lighting after a ray actually hits the geometry.
    if (hit > 0.5) {
        vec3 normal = lumenNormal(position, time);
        vec3 lightDirection = normalize(vec3(-0.48, 0.72, 0.62));
        vec3 viewDirection = normalize(origin - position);
        vec3 halfDirection = normalize(lightDirection + viewDirection);
        float diffuse = max(dot(normal, lightDirection), 0.0);
        float specular = pow(max(dot(normal, halfDirection), 0.0), 36.0);
        float fresnel = pow(1.0 - max(dot(normal, viewDirection), 0.0), 2.2);
        edgeLight = 0.16 + 0.48 * diffuse + 0.62 * specular + 0.38 * fresnel;
    }
    return vec2(edgeLight, material);
}

void main(void) {
    vec2 uv = tex_coord0;
    vec2 p = (uv - vec2(0.5)) * vec2(
        max(u_resolution.x / max(u_resolution.y, 1.0), 0.5), 1.0
    );
    float t = u_time;
    float focusShift = (u_focus.x - 0.5) * 0.12;
    float horizon = 0.49 + 0.025 * sin(t * 0.23) + focusShift;
    float perspective = 1.0 / max(0.16, abs(uv.y - horizon) + 0.055);

    float warp = sin(p.x * 8.2 + t * 0.48)
               + 0.38 * sin(p.x * 17.0 - t * 0.31 + p.y * 5.0);
    float contour = sin((uv.y - horizon) * (18.0 + perspective * 7.0)
                      + warp * 0.20 - t * 0.72);
    float contourLines = pow(max(0.0, 1.0 - abs(contour)), 12.0);

    float waveA = sin(p.x * 8.0 + t * 0.65 + sin(p.y * 5.0 - t * 0.22));
    float waveB = sin(p.x * 13.0 - t * 0.38 + p.y * 3.2);
    float sheet = lineGlow(p.y - 0.12 * waveA - 0.035 * waveB, 0.018);
    float sheet2 = lineGlow(p.y + 0.19 * waveB + 0.025 * waveA, 0.012);

    float apertureX = 0.5 + 0.035 * sin((uv.y * 6.0) + t * 0.42)
                            + focusShift * 0.25;
    float aperture = lineGlow(uv.x - apertureX, 0.0028)
                   * smoothstep(0.02, 0.22, uv.y)
                   * (1.0 - smoothstep(0.78, 0.98, uv.y));

    // Concentric orbital traces create a layered spatial focal structure.
    vec2 radial = vec2(
        (uv.x - (0.5 + focusShift * 0.30)) * 1.18,
        (uv.y - 0.50) * 0.76
    );
    float radius = length(radial);
    float ringField = lineGlow(fract(radius * 15.0 - t * 0.085) - 0.5, 0.032);
    float angle = atan(radial.y, radial.x);
    float arcMask = smoothstep(-0.35, 0.72, sin(angle * 3.0 + t * 0.19));
    float orbitalArcs = ringField * arcMask;
    float coreGlow = exp(-dot(radial, radial) * 42.0);
    float touchHalo = exp(-dot(
        (uv - u_focus) * vec2(max(u_resolution.x / max(u_resolution.y, 1.0), 0.5), 1.0),
        (uv - u_focus) * vec2(max(u_resolution.x / max(u_resolution.y, 1.0), 0.5), 1.0)
    ) * 34.0);

    // A small fixed particle field stays inexpensive on mobile GLES 2.0.
    float motes = 0.0;
    for (int i = 0; i < 7; i++) {
        float seed = float(i);
        vec2 motePos = vec2(
            fract(seed * 0.618 + t * (0.018 + seed * 0.0015)),
            fract(seed * 0.371 + 0.17 + sin(t * 0.18 + seed) * 0.16)
        );
        vec2 delta = (uv - motePos) * vec2(
            max(u_resolution.x / max(u_resolution.y, 1.0), 0.5), 1.0
        );
        motes += exp(-dot(delta, delta) * 2200.0);
    }

    // Ray-marched signed-distance geometry: two rotating toroidal rings and a core.
    // Fixed iteration count keeps the GLES 2.0 path predictable on mobile GPUs.
    float objectAspect = max(u_resolution.x / max(u_resolution.y, 1.0), 0.5);
    vec2 objectPlane = (uv - vec2(0.5)) * vec2(objectAspect, 1.0);
    float objectRegion = length(objectPlane);
    vec2 spatialObject = vec2(0.0);
    // Skip the expensive SDF ray march outside the visible focal volume.
    // This keeps the fixed-step 3D calculation concentrated around the object.
    if (objectRegion < 0.54) {
        spatialObject = raymarchLumen(uv, t, objectAspect);
        spatialObject.x *= 1.0 - smoothstep(0.48, 0.54, objectRegion);
    }
    float objectHit = spatialObject.x;
    float objectMaterial = spatialObject.y;

    float horizonGlow = exp(-abs(uv.y - horizon) * 16.0);
    float scan = 0.5 + 0.5 * sin(uv.y * u_resolution.y * 0.32 - t * 2.0);
    float sideFade = smoothstep(0.0, 0.16, uv.x) * (1.0 - smoothstep(0.84, 1.0, uv.x));
    float verticalFade = smoothstep(0.0, 0.13, uv.y) * (1.0 - smoothstep(0.86, 1.0, uv.y));
    float vignette = sideFade * verticalFade;

    vec3 base = vec3(0.004, 0.012, 0.022);
    vec3 light = u_accent * (
          0.16 * contourLines
        + 0.28 * sheet
        + 0.16 * sheet2
        + 0.54 * aperture
        + 0.22 * horizonGlow
        + 0.24 * orbitalArcs
        + 0.22 * coreGlow
        + 0.10 * touchHalo
        + 0.48 * motes
    );
    float grid = lineGlow(fract((uv.y - horizon) * perspective * 0.72) - 0.5, 0.018);
    light += u_accent * grid * 0.045 * smoothstep(0.42, 0.95, uv.y);
    light += vec3(0.22, 0.72, 0.88) * scan * aperture * 0.12;
    light += vec3(0.28, 0.82, 1.0) * motes * 0.18;

    vec3 objectTint = u_accent;
    if (objectMaterial > 1.5 && objectMaterial < 2.5) {
        objectTint = mix(u_accent, vec3(0.72, 0.48, 1.0), 0.42);
    } else if (objectMaterial > 2.5) {
        objectTint = vec3(0.66, 0.96, 1.0);
    }
    light += objectTint * objectHit * 1.15;

    float pulse = 0.82 + 0.18 * sin(t * (1.1 + u_energy * 0.7));
    vec3 color = base + light * vignette * pulse * (0.78 + u_energy * 0.38);
    gl_FragColor = vec4(color, 1.0) * frag_color;
}
"""


class LumenFieldGPU(Widget):
    """Animated 3D SDF scene and spatial-light field rendered by the GPU."""

    PALETTES = {
        "STANDBY": (0.16, 0.82, 1.0),
        "LISTENING": (0.18, 1.0, 0.68),
        "THINKING": (0.78, 0.46, 1.0),
        "SPEAKING": (0.22, 0.92, 1.0),
        "ALERT": (1.0, 0.38, 0.26),
    }

    def __init__(self, **kwargs):
        self.canvas = RenderContext(
            use_parent_projection=True,
            use_parent_modelview=True,
        )
        self.canvas.shader.fs = _FRAGMENT_SHADER
        super().__init__(**kwargs)

        self.phase = 0.0
        self.mode = "STANDBY"
        self.palette = self.PALETTES["STANDBY"]
        self.target_palette = self.palette
        self.energy = 0.32
        self.target_energy = self.energy
        self.focus = (0.5, 0.5)
        self._animation_event = None

        with self.canvas:
            Color(1, 1, 1, 1)
            self._surface = Rectangle(pos=self.pos, size=self.size)

        self.bind(pos=self._sync_geometry, size=self._sync_geometry)
        self._sync_geometry()
        self._sync_uniforms()
        self.resume_animation()

    def _sync_geometry(self, *_):
        self._surface.pos = self.pos
        self._surface.size = self.size
        self._sync_uniforms()

    def _sync_uniforms(self):
        width = max(float(self.width), 1.0)
        height = max(float(self.height), 1.0)
        self.canvas["u_resolution"] = (width, height)
        self.canvas["u_time"] = float(self.phase)
        self.canvas["u_accent"] = self.palette
        self.canvas["u_energy"] = float(self.energy)
        self.canvas["u_focus"] = self.focus

    def set_mode(self, mode):
        self.mode = mode if mode in self.PALETTES else "STANDBY"
        self.target_palette = self.PALETTES[self.mode]
        self.target_energy = {
            "STANDBY": 0.32,
            "LISTENING": 0.92,
            "THINKING": 0.68,
            "SPEAKING": 0.78,
            "ALERT": 1.0,
        }[self.mode]

    def pause_animation(self):
        if self._animation_event is not None:
            self._animation_event.cancel()
            self._animation_event = None

    def resume_animation(self):
        if self._animation_event is None:
            self._animation_event = Clock.schedule_interval(self._tick, 1.0 / 30.0)

    def _tick(self, dt):
        delta = min(max(float(dt), 0.0), 0.1)
        self.phase = (self.phase + delta) % 10000.0
        # Ease palette and energy changes instead of snapping between modes.
        blend = min(1.0, delta * 4.5)
        self.palette = tuple(
            current + (target - current) * blend
            for current, target in zip(self.palette, self.target_palette)
        )
        self.energy += (self.target_energy - self.energy) * blend
        self.canvas["u_time"] = float(self.phase)
        self.canvas["u_accent"] = self.palette
        self.canvas["u_energy"] = float(self.energy)

    def on_touch_down(self, touch):
        if self.collide_point(*touch.pos):
            touch.grab(self)
            local_x = (touch.x - self.x) / max(self.width, 1.0)
            local_y = (touch.y - self.y) / max(self.height, 1.0)
            self.focus = (
                min(1.0, max(0.0, local_x)),
                min(1.0, max(0.0, local_y)),
            )
            self.canvas["u_focus"] = self.focus
        return super().on_touch_down(touch)

    def on_touch_move(self, touch):
        if getattr(touch, "grab_current", None) is self:
            local_x = (touch.x - self.x) / max(self.width, 1.0)
            local_y = (touch.y - self.y) / max(self.height, 1.0)
            self.focus = (
                min(1.0, max(0.0, local_x)),
                min(1.0, max(0.0, local_y)),
            )
            self.canvas["u_focus"] = self.focus
        return super().on_touch_move(touch)

    def on_touch_up(self, touch):
        if getattr(touch, "grab_current", None) is self:
            touch.ungrab(self)
            return True
        return super().on_touch_up(touch)
