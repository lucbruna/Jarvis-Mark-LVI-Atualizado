# Recursos Supremos do JARVIS — Mark LVI

Guia prático dos módulos adicionados para transformar o JARVIS em um assistente
desktop com HUD 3D ultra-realista, controle por rosto, mãos e voz, visão de
webcam e execução autônoma sem limite de ferramentas predefinidas.

Tudo roda **localmente** por padrão (sem nuvem obrigatória, sem GPU e sem
OpenGL): renderização por `numpy` + `QPainter`, reconhecimento facial LBPH do
OpenCV, MediaPipe Hands (ou fallback por movimento do OpenCV) e `faster-whisper`.

---

## 1. HUD 3D Ultra-Realista (`core/holo3d.py`)

Clique no botão do HUD na interface para alternar entre três centros:

```
🧑  HUD: ANIMATED FACE  ->  ✨  HUD: ULTRA 3D CORE  ->  ◉  HUD: REACTOR CORE
```

O `Ultra3DStage` renderiza um "núcleo quântico" com:

- Esfera orgânica deslocada por ruído senoidal (malha UV com ordenação por profundidade).
- Casca holográfica translúcida com **Blinn-Phong** (luz principal, preenchimento e contraluz), **Fresnel** nas bordas e **bloom volumétrico**.
- Três anéis giroscópicos girando em eixos independentes, coroa de energia e retícula flutuante.
- Campo de partículas orbitais e estrelas com parallax.
- Scanlines, vinheta e reação em tempo real ao nível de áudio e ao estado do assistente (`listening`, `thinking`, `speaking`, `alert`).

API:

```python
from core.holo3d import Ultra3DStage
stage = Ultra3DStage()
stage.step(dt, amp=0.35, speaking=True, state="speaking")
stage.paint(painter, cx, cy, r, primary, accent, bg)
```

Persistência: `memory/config_manager.py` → `save_hud_style("ultra3d")`
(aceita `"face"`, `"ultra3d"`, `"core"`).

---

## 2. Identidade Facial e Bloqueio (`core/face_engine.py`, `plugins/face_auth.py`)

Cadastro e reconhecimento **100% offline** via OpenCV LBPH. Dados salvos em:

```
config/faces/<nome>/*.png     # amostras cadastradas
config/faces/model.yml        # modelo LBPH treinado
config/faces/labels.json      # mapeamento id -> nome
config/faces/pin.json         # PIN de contingência (opcional)
```

Comandos de voz / chamadas do plugin `face_auth`:

| `action` | Efeito |
| --- | --- |
| `enroll` | Captura `samples` (10–40, padrão 20) frames da webcam e cadastra `name` |
| `identify` | Diz quem está à frente da câmera |
| `list` | Lista pessoas cadastradas |
| `set_pin` | Define PIN de 4–12 dígitos como fallback local de identidade |
| `verify_pin` | Verifica o PIN local sem desbloquear o Windows |
| `lock` | Bloqueia a estação de trabalho (Windows `LockWorkStation`) |
| `unlock` | **Não suportado**: recusa e explica que desbloqueio do Windows exige Windows Hello / Credential Provider |
| `watch` | Monitoramento passivo de presença (apenas registra identidade; nunca desbloqueia nem bloqueia) |
| `stop_watch` | Encerra o monitoramento |

Exemplos: *"cadastre meu rosto como Tom"*, *"quem está na câmera"*,
*"bloquear o computador"*, *"monitorar meu rosto"*.

> **Importante (segurança):** o JARVIS **não desbloqueia o Windows** por
> reconhecimento facial. LBPH é um reconhecedor local simples, **sem detecção de
> vivacidade** — uma foto ou vídeo apresentado à câmera pode enganá-lo. Não é
> autenticação forte nem controle de acesso. Para desbloqueio real do Windows,
> use **Windows Hello** ou um **Credential Provider** suportado pelo sistema.

---

## 3. Controle por Gestos (`core/gesture_engine.py`, `plugins/hand_gesture_control.py`)

Backend principal: **MediaPipe Hands** (21 landmarks 3D por mão).
Fallback: detecção de movimento/skin-mask com OpenCV quando MediaPipe não está
instalado. Eventos com *debounce* e cooldown para não disparar comandos em
rajada.

| Gesto | Ação padrão |
| --- | --- |
| `OPEN_PALM` | Pausar / parar de escutar |
| `FIST` | Silenciar / dormir |
| `POINT` | Mover cursor com a ponta do indicador |
| `PINCH` | Clique esquerdo |
| `PEACE` | Capturar screenshot |
| `THUMBS_UP` | Confirmar / aprovar |
| `THUMBS_DOWN` | Cancelar / rejeitar |
| `OK` | Acordar / iniciar escuta |
| `WAVE` | Cumprimentar |
| `SWIPE_LEFT` / `SWIPE_RIGHT` | Volume / faixa / aba anterior ou seguinte |
| `SWIPE_UP` / `SWIPE_DOWN` | Navegação / rolagem |

Ações do plugin: `start`, `stop`, `status`, `cursor`, `click`, `calibrate`.
Exemplos: *"iniciar controle por gestos"*, *"status dos gestos"*,
*"parar gestos"*.

---

## 4. Ditado por Voz (`core/dictation.py`, `plugins/voice_dictation.py`)

Grava microfone a 16 kHz mono, detecta fim de frase com limiar adaptativo,
transcreve com `faster-whisper` local e cola o texto (Unicode-safe) na janela
em foco. Entende pontuação falada em **português, inglês e espanhol**:

- `ponto`, `vírgula`, `nova linha`, `ponto de interrogação`, `ponto de exclamação`, `dois pontos`
- `period`, `comma`, `new line`, `question mark`
- `punto`, `coma`, `nueva línea`

Ações: `start`, `stop`, `once`, `status`, `paste`, `punctuation`.
Exemplos: *"começar ditado"*, *"escrever por voz"*, *"ditar uma frase"*.

Instalação do backend: `python -m pip install faster-whisper` (consta em
`requirements-optional.txt`). O modelo é baixado na primeira execução e
ficará em cache local.

---

## 5. Visão de Webcam (`plugins/webcam_vision.py`)

| `action` | Efeito |
| --- | --- |
| `snapshot` | Captura imagem da câmera e salva em `JarvisScreenshots/` |
| `describe` | Envia o frame ao modelo de visão e responde `question` |
| `faces` | Conta rostos visíveis |
| `motion` | Detecta movimento |
| `watch` | Vigia `presence` (bloqueia ao sair) ou `intruder` (alerta desconhecido) |
| `stop_watch` / `status` | Encerra / consulta vigilância |

Exemplos: *"o que a câmera está vendo"*, *"tem alguém na frente do computador"*,
*"fique de olho e bloqueie quando eu sair"*.

---

## 6. Executor Supremo (`plugins/supreme_executor.py`)

Execução arbitrária sem catálogo fixo de ferramentas:

| `action` | Efeito |
| --- | --- |
| `run` | Qualquer comando `powershell`/`cmd` em processo filho com `timeout` (1–600 s) |
| `python` | Executa código Python fornecido em processo isolado |
| `elevated` | Executa com administrador via UAC (`ShellExecuteW runas`) |
| `plan` | Pede ao LLM um plano JSON de passos e executa cada etapa autonomamente |
| `status` / `history` | Estado e histórico recente de execuções |

Exemplos: *"execute `git status`"*, *"rode este script Python..."*,
*"faça uma tarefa em vários passos: ..."*, *"execute como administrador ..."*.

### Segurança e permissão

Por padrão, ações destrutivas passam pelo gate visual `core.confirm.request()`
e pelo `permission_gate`. O modo **irrestrito** é opt-in explícito e remove
essas travas:

```json
// config/api_keys.json
{ "unrestricted_mode": true }
```

Ou via variável de ambiente `MARKLVI_UNRESTRICTED=1`, ou pelo toggle
**Customise Assistant** na interface. O usuário pode escolher liberar tudo sem
limitações; o JARVIS nunca apaga dados sem permissão enquanto esse modo estiver
desligado.

---

## 7. Instalação e verificação

```bash
python -m pip install -r requirements.txt
python -m pip install -r requirements-optional.txt   # faster-whisper, mediapipe, etc.
python -m compileall -q .
python -m pytest tests/ -q
python -m providers._tests
```

Dependências opcionais por recurso:

| Recurso | Pacote |
| --- | --- |
| HUD 3D | `numpy`, `PyQt6` (base) |
| Reconhecimento facial, visão, gestos (fallback) | `opencv-contrib-python` (inclui `cv2.face`/LBPH; não instalar `opencv-python` junto) |
| Gestos completos (21 landmarks) | `mediapipe` |
| Ditado local | `faster-whisper` |

## 8. Arquivos adicionados

```
core/holo3d.py                    # palco 3D software
core/face_engine.py               # LBPH local
core/gesture_engine.py            # MediaPipe / OpenCV + debounce
core/dictation.py                 # Whisper + pontuação falada
plugins/face_auth.py              # identidade facial / lock (sem unlock do Windows)
plugins/hand_gesture_control.py   # comandos de gesto / cursor
plugins/voice_dictation.py        # comandos de ditado
plugins/webcam_vision.py          # comandos de câmera / vigilância
plugins/supreme_executor.py       # shell / Python / UAC / planner
tests/test_supreme_features.py    # testes unitários dos novos módulos
```

---

## 9. HUD compacto e indicadores de status

`Ctrl+Shift+M` (ou o botão **COMPACT HUD** em ⚙) alterna o modo compacto,
persistido em `config/api_keys.json` (`hud_compact`). O centro do HUD, a fonte
de estado e a onda são reduzidos sem esconder nenhum controle. A linha de
status exibe, sem segredos, o provedor ativo e o estado do último agente.

## 10. Agentes especializados e reconhecimento de objetos

- `core/multi_agent.py` + `plugins/multi_agent.py`: 9 papéis especializados
  (`coordinator`, `research`, `coding`, `files`, `automation`, `analysis`,
  `vision`, `voice`, `planning`), contexto filtrado por papel, retry,
  confirmação para ações sensíveis e histórico atômico em
  `memory/agent_history.json` (ignorado pelo git). Ações: `run`, `history`,
  `roles`. `decompose()` e `run_parallel()` permanecem compatíveis.
- `plugins/object_detection.py`: captura um único quadro (webcam, tela ou
  arquivo), codifica em memória e usa o provedor de visão configurado, com
  suplemento offline HOG para pessoas. Sem modelos locais pesados e sem gravar
  imagens em disco.

Testes: `tests/test_multi_agent.py`, `tests/test_object_detection.py`,
`tests/test_resilience.py` e `tests/test_hud_memory_extensions.py`.
