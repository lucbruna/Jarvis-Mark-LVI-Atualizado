# Guia de Instalação, Configuração e Solução de Problemas — MARK LVI

Manual em português (pt-BR) para o `lucbruna/Jarvis-Mark-LVI-Atualizado`.
Cobre instalação limpa, configuração de chaves/provedores, câmeras residenciais,
permissões do Windows, atalhos e diagnóstico de falhas.

---

## 1. Requisitos

| Item | Mínimo / recomendado |
|---|---|
| Sistema | Windows 10/11 x64 (também roda em macOS/Linux para testes) |
| Python | **3.11** (versão validada na CI) |
| CPU / RAM | i7-14700 / 32 GB DDR5 como referência; o HUD é renderizado por software (`numpy` + `QPainter`), **não exige GPU** |
| GPU | Opcional. GTX 1060 ou superior apenas acelera detecção de câmeras se `opencv` tiver backend CUDA; o padrão é CPU |
| Rede | Internet para Gemini Live e provedores em nuvem; rede local (LAN) para câmeras IP |

Dependências obrigatórias: `requirements.txt` (inclui `PyQt6`, `numpy`,
`opencv-contrib-python` — necessário para `cv2.face`/LBPH —, `google-genai`,
`httpx`, `cryptography`, `fastapi`).
Extras pesados (opt-in): `requirements-optional.txt` (`pandas`, `pydub`,
`mediapipe`, `faster-whisper`, `piper-tts`, `openwakeword`).

---

## 2. Instalação limpa

```powershell
git clone https://github.com/lucbruna/Jarvis-Mark-LVI-Atualizado.git
cd Jarvis-Mark-LVI-Atualizado
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
python main.py
```

Extras opcionais (instaláveis também com um clique pelo painel de configurações):

```powershell
python -m pip install -r requirements-optional.txt
python -m playwright install chromium
```

> **Nota sobre extras em Python 3.15+:** `faster-whisper` depende de `av` (PyAV),
> que ainda não publica wheels para Python 3.15 e exige compilação local. Use
> **Python 3.11** (recomendado e validado na CI) se quiser ditado local com
> Whisper. Não instale `opencv-python` junto com `opencv-contrib-python`:
> as duas distribuições conflitam no módulo `cv2` e quebram `cv2.face` (LBPH).
> Após instalar extras, verifique com
> `python -c "import cv2; print(cv2.__version__, hasattr(cv2, 'face'))"`;
> se `face` não aparecer, reinstale `opencv-contrib-python` por último.
> Sem esses extras o app continua funcionando com gestos OpenCV, voz do
> sistema/nuvem e visão por provedor.

### Build e instalador Windows

Os scripts de build e o instalador usam o **mesmo** caminho de saída:
`dist_nuitka\Mark-LVI.exe`.

```powershell
.\scripts\build_nuitka.ps1      # ou: python scripts/build_nuitka.py
iscc installer\marklvi.iss      # Inno Setup → installer\output\MarkLVI-Setup-1.0.0.exe
```

O instalador (`PrivilegesRequired=lowest`) instala o executável, `config\`,
`memory\`, `docs\` e `readme.md`, e cria atalhos no menu Iniciar / área de
trabalho (opcional). Para **desinstalar**, use *Adicionar ou remover programas*
ou o atalho *Uninstall* do menu Iniciar. Para **atualizar**, rode o instalador
novamente sobre a instalação existente: `config\` e `memory\` são preservados.

> O usuário é o mesmo do sistema; não é necessário executar como administrador.
> Ações que alteram o sistema passam pelo portão de permissões e, quando
> aplicável, pelo UAC do Windows.

### Atualização automática incremental

O aplicativo verifica o GitHub ao abrir e a cada 24h, aplicando somente o que
mudou (`git fetch/merge --ff-only` + `pip` apenas se `requirements.txt`
mudou; no exe, patch binário bsdiff validado por SHA-256). Para desativar a
aplicação automática ou ajustar o intervalo, veja
[docs/ATUALIZACOES.md](ATUALIZACOES.md).

---

## 3. Configuração inicial e segurança de `config/api_keys.json`

Toda a configuração fica em **`config/api_keys.json`** (já ignorado pelo git).
O arquivo é **cifrado em repouso** desde esta versão:

- Formato gravado: `{"__jarvis_encrypted__": "fernet:<base64>"}` (ou
  `dpapi:<base64>` no Windows quando `cryptography` não estiver disponível).
- Chave de máquina: `config/.jarvis.key` (32 bytes, permissão restrita ao
  usuário; também ignorada pelo git). No Windows sem `cryptography`, usa-se
  DPAPI do usuário atual.
- **Migração automática:** se existir um `api_keys.json` antigo em texto plano,
  ele continua sendo lido normalmente e é regravado cifrado na primeira
  alteração. Nenhuma chave precisa ser re-digitada.
- **Backups automáticos cifrados:** antes de cada gravação, a versão anterior é
  copiada para `config/backups/api_keys.<data>.enc` (máximo de 5, sempre
  cifrada e com permissão restrita). `core.secure_config.list_backups()` lista
  e `restore_backup(caminho)` restaura a configuração anterior.
- Se o arquivo estiver corrompido ou a chave de máquina for perdida, faça
  backup de `config/.jarvis.key` junto com `config/api_keys.json`; sem a chave,
  um envelope cifrado não pode ser recuperado.

Configurações mais usadas:

| Chave | Finalidade |
|---|---|
| `gemini_api_key` | Chave da API Gemini Live (modo padrão) |
| `assistant_name`, `user_name` | Nome do assistente e como ele deve te chamar |
| `voice_name` | Voz (Charon, Puck, Kore, Fenrir, Aoede) |
| `hud_style` | `face`, `core` ou `ultra3d` |
| `hud_compact` | `true` reduz margens/centro e onda do HUD (atalho `Ctrl+Shift+M`), mantendo todos os controles |
| `llm_max_attempts` | Limite opcional de tentativas por turno no failover (padrão: tentar todos os provedores ordenados) |
| `tts_fallback` | ID do provedor de voz reserva (padrão automático: `system_tts` quando disponível); só atua antes do primeiro áudio |
| `voice_name`, `input_device`, `output_device` | Voz e nome dos dispositivos de áudio (não índices) |
| `wake_word_enabled`, `push_to_talk_enabled`, `thinking_enabled` | Modos de captura e raciocínio |
| `dashboard_https` | Ativa HTTPS no dashboard remoto (gera certificado automaticamente) |
| `unrestricted_mode` | **Opt-in perigoso**: desliga restrições de caminho/processo/confirmação |
| `providers` | Modo `gemini`/`pipeline`, credenciais, `pipeline`, `sidecar`, fallbacks |
| `plugin_config[<namespace>]` | Tokens e opções de plugins |

Também é possível definir `MARKLVI_UNRESTRICTED=1` no ambiente para habilitar o
modo irrestrito temporariamente. **Desligado por padrão.** Nunca ative sem
entender que ações destrutivas deixam de ser bloqueadas.

---

## 4. Provedores, `/models` e failover

Abra o painel **ENGINE & PROVIDERS** nas configurações do HUD.

- **Modo Gemini (padrão):** não exige nada além de `gemini_api_key`.
- **Modo Pipeline:** combina STT → LLM → TTS de provedores locais ou de nuvem
  (Ollama, LM Studio, OpenAI, Groq, DeepSeek, OpenRouter, etc.).
- **TEST:** faz uma sonda real de conectividade em uma thread separada (não
  congela a interface), nunca exibe chaves/tokens e detecta se o modelo aceita
  imagem (visão).
- **Descoberta `/models`:** ao selecionar um endpoint, o painel consulta
  automaticamente `/models` (ou `/api/tags` no Ollama) em segundo plano e
  preenche a lista de modelos; o botão **LIST** força a leitura.
- **Failover com recuperação contínua:** `providers/failover.py` só troca de
  provedor **antes** do primeiro evento de saída (palavra ou chamada de
  ferramenta), evitando resposta duplicada ou ação repetida. Um provedor que
  falha entra em repouso com backoff exponencial; expirado o repouso, ele é
  sondado uma vez e reintegrado automaticamente se voltar a responder.
  `failure_history()` registra quedas/trocas/recuperações usando apenas o tipo
  do erro (nunca mensagens que possam conter chaves).
- **Fallback de voz:** se o TTS principal falhar antes de emitir áudio, o app
  tenta o reserva (`tts_fallback` ou voz do sistema); depois do primeiro chunk
  de áudio não há segunda fala, para não duplicar a resposta.

---

## 5. Voz, microfone, webcam, gestos e HUD

| Recurso | Como usar |
|---|---|
| Fala / microfone | Configurar `input_device` / `output_device` pelo nome; `TEST` no painel de áudio |
| Ditado local (opcional) | `faster-whisper` (CPU, sem ffmpeg); instalar via painel ou `requirements-optional.txt` |
| Reconhecimento facial | `core/face_engine.py` (OpenCV LBPH offline, sem GPU); cadastro pelo painel de faces |
| Gestos de mão | `core/gesture_engine.py` (MediaPipe Hands opcional); no **JARVIS ULTRA**, a webcam **só** abre após clicar em **ENABLE HAND TRACKING** |
| HUD 3D | `core/holo3d.py` (PBR-style por software); alternar entre `face` / `core` / `ultra3d` em ⚙ |

**Atalhos:**

| Tecla | Ação |
|---|---|
| `Ctrl+Shift+J` | Abre/fecha o centro de comando **JARVIS ULTRA** (HUD fullscreen + gestos) |
| `Ctrl+Shift+C` | Abre **📷 HOME SECURITY** (câmeras residenciais) |
| `Ctrl+Shift+M` | Ativa/desativa o **HUD compacto** (persistente) |
| `F11` | Tela cheia do HUD |
| `F4` | Silenciar / ativar áudio |
| `Esc` | Fechar overlay / interromper |
| Push-to-talk | Tecla configurável em `ui.py` (`push_to_talk_enabled`) |

---

## 6. Visão e Segurança Residencial (resumo)

Opt-in e **desligada por padrão**. Cadastra câmeras da LAN por IP, RTSP ou
descoberta ONVIF, testa conexão, mostra preview e detecta movimento/pessoas em
CPU (OpenCV MOG2 + HOG), integrando alertas ao HUD/voz.

- Validação **LAN-only** (bloqueia SSRF e endereços de metadados de nuvem).
- Senhas cifradas em repouso (Fernet/DPAPI), nunca exibidas em logs/UI.
- Timeouts de abertura/leitura via FFmpeg; nenhuma dependência de GPU.
- Guia completo com apêndice para iCSee / X6-WEQ / ONVIF:
  [docs/RESIDENTIAL_VISION.md](RESIDENTIAL_VISION.md).

---

## 7. Dashboard remoto, backup e memória

- Dashboard FastAPI para controle pelo celular; ative `"dashboard_https": true`
  em `config/api_keys.json` para HTTPS com certificado gerado automaticamente.
- Memória de longo prazo e cache ficam em `memory/` e sobrevivem a reinícios.
- No painel **WHAT JARVIS REMEMBERS** é possível **editar** qualquer valor,
  **EXPORTAR** para JSON e **IMPORTAR** mesclando sem apagar o que já existe
  (`memory.memory_manager.export_memory` / `import_memory`).
- Use `plugins/backup.py` para cópias de segurança de configuração e memória.
- **Agentes especializados:** o plugin `multi_agent` (`run | history | roles`)
  coordena 9 papéis (coordenação, pesquisa, código, arquivos, automação,
  análise, visão, voz, planejamento) em paralelo, com contexto filtrado por
  papel, retry e histórico em `memory/agent_history.json`. Ações sensíveis
  exigem confirmação.
- **Reconhecimento de objetos:** o plugin `object_detection` analisa uma imagem
  da webcam, da tela ou de arquivo via provedor de visão, com suplemento HOG
  offline para pessoas; nada é gravado em disco sem solicitação.

---

## 8. Solução de problemas

| Sintoma | Verificação |
|---|---|
| `Não é possível cifrar a configuração` | Instale `cryptography` (`python -m pip install -r requirements.txt`) ou rode no Windows (DPAPI) |
| `api_keys.json` parece ilegível | É o envelope cifrado esperado; use o painel ou `core.secure_config.read_config()`, não edite à mão |
| Chave perdida após formatar PC | `config/.jarvis.key` é específica da máquina; reconfigure a chave da API |
| Câmera IP não conecta | Confirme IP/RTSP na LAN, usuário/senha, portas e FFmpeg; use `TESTAR` no painel 📷 HOME SECURITY; veja `docs/RESIDENTIAL_VISION.md` |
| `TEST` do provedor falha | Confira `base_url`, modelo e chave; a mensagem já redige segredos; teste `curl` no mesmo endpoint |
| Erro de microfone/câmera no Windows | Verifique privacidade do Windows (Acesso a microfone/câmera) e selecione o dispositivo pelo **nome** |
| Janela não abre em ambiente headless/CI | Use `QT_QPA_PLATFORM=offscreen` e bibliotecas Qt (`libegl1`, `libgl1`, `libxkbcommon-x11-0`, `libdbus-1-3`, `xvfb`) |
| Ações bloqueadas | Confira o portão de permissões; `unrestricted_mode` é opt-in e não deve ser usado por padrão |

---

## 9. Testes

```powershell
python -m pytest tests/ -q          # testes unitários
python -m providers._tests          # auto-testes do pipeline de provedores
python -m compileall -q .           # checagem de sintaxe
```

> Depois de rodar `python -m providers._tests`, o arquivo `memory/cache.json`
> pode ser alterado pelos testes; restaure com
> `git checkout -- memory/cache.json` se necessário.

### Diagnóstico físico no Windows

Para reunir evidências de hardware, dispositivos, permissões de microfone/câmera,
dependências e arquivos instalados (somente leitura, sem executar o assistente):

```powershell
powershell -ExecutionPolicy Bypass -File scripts\verify_windows.ps1
# ou, para salvar o relatório:
powershell -ExecutionPolicy Bypass -File scripts\verify_windows.ps1 -OutFile relatorio_windows.txt
```

A validação de voz, webcam, gestos, HUD, UAC, câmeras IP, chamadas reais a
provedores e instalação limpa/atualização/desinstalação continua sendo manual
no computador do usuário (não é automatizável na CI Linux).

---

## 10. Outros documentos

- [docs/RESIDENTIAL_VISION.md](RESIDENTIAL_VISION.md) — câmeras IP/RTSP/ONVIF
- [docs/SUPREME_FEATURES.md](SUPREME_FEATURES.md) — HUD 3D, faces, gestos, ditado
- [docs/PERFORMANCE.md](PERFORMANCE.md) — uso de CPU/RAM/GPU
- [docs/API.md](API.md), [docs/plugins.md](plugins.md), [docs/OFFLINE.md](OFFLINE.md), [docs/ANDROID.md](ANDROID.md), [docs/I18N.md](I18N.md)
