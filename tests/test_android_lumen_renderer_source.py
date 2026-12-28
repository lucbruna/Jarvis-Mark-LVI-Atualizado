from pathlib import Path


RENDERER = (
    Path(__file__).resolve().parents[1]
    / "android"
    / "jarvis_mobile"
    / "lumen_renderer.py"
)


def test_lumen_renderer_uses_a_gpu_fragment_shader():
    source = RENDERER.read_text(encoding="utf-8")
    assert "RenderContext(" in source
    assert "self.canvas.shader.fs = _FRAGMENT_SHADER" in source
    assert "gl_FragColor" in source
    assert "uniform float u_time" in source
    assert "uniform vec3 u_accent" in source


def test_lumen_renderer_updates_uniforms_instead_of_rebuilding_canvas():
    source = RENDERER.read_text(encoding="utf-8")
    assert "Clock.schedule_interval(self._tick, 1.0 / 30.0)" in source
    assert 'self.canvas["u_time"] = float(self.phase)' in source
    assert "self.canvas.clear()" not in source
    assert "for step in range(65)" not in source


def test_lumen_renderer_keeps_all_jarvis_operating_states():
    source = RENDERER.read_text(encoding="utf-8")
    for state in ("STANDBY", "LISTENING", "THINKING", "SPEAKING", "ALERT"):
        assert f'"{state}"' in source


def test_lumen_renderer_has_touch_parallax_and_lifecycle_controls():
    source = RENDERER.read_text(encoding="utf-8")
    assert "def on_touch_down(self, touch):" in source
    assert "def on_touch_move(self, touch):" in source
    assert "def pause_animation(self):" in source
    assert "def resume_animation(self):" in source



def test_lumen_shader_contains_spatial_orbits_and_reactive_particles():
    source = RENDERER.read_text(encoding="utf-8")
    assert "float orbitalArcs" in source
    assert "float coreGlow" in source
    assert "float touchHalo" in source
    assert "for (int i = 0; i < 7; i++)" in source
    assert "motes += exp(-dot(delta, delta) * 2200.0)" in source



def test_lumen_state_changes_are_eased_over_multiple_frames():
    source = RENDERER.read_text(encoding="utf-8")
    assert "self.target_palette = self.PALETTES[self.mode]" in source
    assert "self.target_energy =" in source
    assert "blend = min(1.0, delta * 4.5)" in source
    assert "current + (target - current) * blend" in source



def test_mobile_app_pauses_and_resumes_lumen_with_foreground_lifecycle():
    app_source = (
        Path(__file__).resolve().parents[1] / "android" / "main.py"
    ).read_text(encoding="utf-8")
    pause = app_source.split("def on_pause(self):", 1)[1].split(
        "def on_resume(self):", 1
    )[0]
    resume = app_source.split("def on_resume(self):", 1)[1].split(
        "def _sync_bg(self,", 1
    )[0]
    assert "self.reactor_core.pause_animation()" in pause
    assert "self.voice.pause()" in pause
    assert "self.reactor_core.resume_animation()" in resume
    assert "self.voice.resume()" in resume



def test_lumen_contains_raymarched_3d_signed_distance_geometry():
    source = RENDERER.read_text(encoding="utf-8")
    assert "float sdTorus(vec3 p, vec2 torus)" in source
    assert "float sdSphere(vec3 p, float radius)" in source
    assert "vec2 lumenScene(vec3 p, float time)" in source
    assert "vec2 raymarchLumen(vec2 uv, float time, float aspect)" in source
    assert "for (int step = 0; step < 20; step++)" in source
    assert "light += objectTint * objectHit * 1.15" in source



def test_lumen_raymarch_is_bounded_to_the_focal_volume():
    source = RENDERER.read_text(encoding="utf-8")
    assert "float objectRegion = length(objectPlane);" in source
    assert "if (objectRegion < 0.54)" in source
    assert "spatialObject.x *= 1.0 - smoothstep(0.48, 0.54, objectRegion);" in source



def test_lumen_sdf_uses_surface_normals_and_specular_lighting():
    source = RENDERER.read_text(encoding="utf-8")
    assert "vec3 lumenNormal(vec3 p, float time)" in source
    assert "float epsilon = 0.004;" in source
    assert "float diffuse = max(dot(normal, lightDirection), 0.0);" in source
    assert "float specular = pow(max(dot(normal, halfDirection), 0.0), 36.0);" in source
    assert "float fresnel = pow(1.0 - max(dot(normal, viewDirection), 0.0), 2.2);" in source
    shader = source.split("vec2 raymarchLumen", 1)[1].split("\n}\n\nvoid main", 1)[0]
    assert "if (hit > 0.5)" in shader
    assert shader.index("if (hit > 0.5)") < shader.index("lumenNormal(position, time)")

def test_android_ui_source_has_valid_utf8_and_no_mojibake():
    app_path = Path(__file__).resolve().parents[1] / "android" / "main.py"
    raw_source = app_path.read_bytes()
    source = raw_source.decode("utf-8")
    forbidden_fragments = (
        "Ã§", "Ã£", "Ãµ", "Ã¡", "Ã©", "Ã­", "Ã³", "Ãº",
        "Ã€", "Ã‚", "Ãƒ", "Ã‰", "Ã“", "Ãš", "â€¢", "â€º",
        "â€¦", "ï¿½",
    )
    found = [fragment for fragment in forbidden_fragments if fragment in source]
    assert not found, f"Android UI contains mojibake fragments: {found}"
    for expected in ("Aguardando instruções", "Núcleo móvel", "MEMÓRIA", "NÚCLEO LOCAL RETOMADO"):
        assert expected in source
