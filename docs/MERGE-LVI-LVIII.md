# Mesclagem Mark LVI Atualizado + JARVIS Mark-LVIII ATUALIZADO

Data: 2026-12-25. Base: **Mark-LVIII** (`lucbruna/JARVIS-Mark-LVIII-ATUALIZADO`)
instalado nesta pasta sobre o backup do instalador LVI
(`Mark LVI-backup-LVI`, ao lado, com `.exe`, `config/.jarvis.key` e
`memory/cache.json` preservados e restaurados).

A tela principal é **somente a do LVIII**: o pacote `gui/` foi copiado sem
alteração (hash dos 12 arquivos idêntico ao repositório de origem). Nenhuma
edição desta mesclagem tocou `gui/`, `ui.py` ou `main.py`.

## Qual dos dois é melhor em cada área

### 🔒 Segurança — LVIII vence na base; LVI vence no cofre de arquivos

| | Mark LVI Atualizado | Mark-LVIII |
|---|---|---|
| `api_keys.json` | Envelope cifrado Fernet/DPAPI com backup rotativo cifrado (`core/secure_config.py`, chave `config/.jarvis.key`) | JSON puro, mas escrita atômica com trava (`_locked`), arquivo corrompido preservado como `.broken-<hora>` em vez de apagado |
| Vazamento via git | `.gitignore` herdado | Corrigido: comentários na mesma linha quebravam 6 regras (chave de API, chave TLS do dashboard, sessão WhatsApp, tokens Google poderiam ter sido commitados) + PIN PBKDF2, Face Lock, tela de bloqueio |
| Leitores do config | Tudo via `secure_config.read_config()` | ~15 módulos leem o JSON direto (`core/gemini.py:385`, `dashboard/server.py`, `actions/*`, `gui/*`) — envelope de arquivo inteiro quebraria todos |

**Mescla:** o LVIII ficou como store principal (semântica do shim intacta,
o que ~53 plugins do fork esperam), e a criptografia do LVI entrou no mesmo
`core/secure_config.py` para uso com caminho explícito: `encrypt_text`/
`decrypt_text`, envelope `__jarvis_encrypted__`, backups cifrados
(`list_backups`/`restore_backup`), migração automática de JSON legado na
primeira escrita. A sua `.jarvis.key` antiga foi preservada e é a chave
desse cofre. O teste do LVI que exigia o `config_manager` inteiro cifrado
foi adaptado (ver "Testes adaptados") — cifrar o arquivo todo é
incompatível com os leitores diretos do LVIII sem reescrever os 15 módulos.

### 📡 Monitoramento — LVIII vence funcionando; LVI tinha utilitários

LVIII: medidores CPU/RAM/GPU/disco na HUD (`gui/metrics.py`), sparkline de
rede, painel WINDOWS, tarefas de fundo com checkpoint, rotinas, watch de
notícias. LVI: `core/telemetry.py` (OpenTelemetry opcional), `core/profiler.py`,
`core/sentry.py`, `core/rate_limit.py` — úteis, mas **órfãos até no LVI**
(0 referências fora deles mesmos). Os quatro foram copiados e ficam
disponíveis como utilitários no-op seguros; nada foi religado às cegas no
loop de voz. `core/noise_gate.py`/`noise_suppress.py` idem (copiados,
`JARVIS_NOISE_GATE` por ambiente).

### 🛠️ Desenvolvimento — LVIII vence na arquitetura; LVI no entorno

LVIII: `gui/` em pacote (12 módulos), `agents/*.md`, engine de tarefas,
`providers/` declarativo, 10 testes. LVI mesclado: 4 workflows de CI
(`.github/workflows/`), `scripts/` (Nuitka, `verify_windows.ps1`),
`patcher.py`, specs PyInstaller/Android, `requirements-optional.txt`,
`installer/marklvi.iss` e **14 arquivos de teste** a mais. O `core/sandbox.py`
do LVI (subprocesso isolado) foi copiado, mas o `dev_agent` do LVIII já roda
tudo via `subprocess.run` com timeout — nada a religar.

### 🔌 Conexão — LVIII vence; LVI reforçou o failover

LVIII: `dashboard/server.py` (60 KB, TLS + pareamento QR), escada de modelos
Gemini medida, provedores locais/remotos, shim `secure_config` que ressuscita
os ~53 plugins do fork que morriam com `No module named 'core.secure_config'`.
Mesclado do LVI: `providers/failover.py` + `providers/fallback_profiles.py`,
getters/salva de perfis de fallback de LLM no `config_manager`
(`get_llm_fallbacks`, `get_llm_fallback_profiles`,
`_normalize_llm_fallback_profiles`, `save_providers(llm_fallbacks=…,
llm_fallback_profiles=…)`), vozes Piper `pt_BR-faber`, `en_US-amy`,
`ar_JO-kareem` e o auto-update incremental (`core/updater.py` +
`plugins/updater.py`, que convive com o `jarvis_updater` do LVIII).

## O que foi portado para dentro do código LVIII

- `memory/memory_manager.py`: busca semântica opcional do LVI em `_score`
  (só ativa com `sentence-transformers` instalado; sem ele, comportamento
  LVIII idêntico), `_validate_memory_file`, `export_memory`, `import_memory`.
- `memory/config_manager.py`: `get_hud_compact`/`save_hud_compact` e toda a
  família de fallback/profiles de LLM, sobre os padrões de escrita travada
  do LVIII.
- `core/secure_config.py`: mescla descrita acima.
- `plugins/jarvis_doctor.py`: correção do erro real — o relatório com emoji
  quebrava no console cp1252 do Windows (`UnicodeEncodeError` →
  "status=failed"); agora o plugin reconfigura stdout/stderr para UTF-8,
  mesmo padrão de `setup.py`/`main.py`.
- Arquivos novos do LVI: `core/{noise_gate,noise_suppress,profiler,rag,rate_limit,sandbox,sentry,telemetry,updater}.py`,
  `providers/{failover,fallback_profiles}.py` + vozes, `plugins/updater.py`,
  `docs/` (10 guias PT-BR), `scripts/`, `.github/workflows/`, specs,
  `patcher.py`, `installer/marklvi.iss`, `requirements-optional.txt`, 14 testes.
- `.gitignore`: `config/.jarvis.key` e `config/i18n/` (legado preservado)
  ignorados — sua chave nunca aparece no `git status`.

Plugins: 152 utilizáveis (154 arquivos menos `_template`/`__init__`).
148 plugins são byte-idênticos entre LVI e LVIII; `media_creator` e
`webcam_vision` divergiam e ficou a versão maior (LVIII).

## O que NÃO foi mesclado (de propósito)

- `ui.py` monolito e `main.py` do LVI: substituídos pelo `gui/` + `main.py`
  do LVIII (a tela principal pedida). O orb 3D do dashboard do LVI
  (`jarvis-core`/`connection-state`/`crypto-state` no `app.html` antigo)
  também não foi portado: é um subsistema CSS/JS acoplado ao par
  cliente/servidor antigo; o LVIII já mostra conexão/criptografia (badge
  AES-GCM) no par casado com `dashboard/server.py`. O arquivo antigo segue
  no backup se quiser de volta.
- Reordenação RAG em `search_memory`: o módulo `core/rag.py` foi copiado e
  o boost semântico entrou em `_score`; a busca continua lexical primeiro,
  como o LVIII garante ("recall não pode custar duas viagens de modelo").
- Electron/.freebuff do LVI: lixo de ferramenta, não copiado.

## Testes adaptados (2, só os que testavam a arquitetura antiga)

1. `tests/test_secure_config.py::test_config_manager_uses_encrypted_store` —
   exigia `api_keys.json` inteiro cifrado pelo `config_manager`; pela decisão
   acima o store principal do LVIII é JSON puro. O teste agora cobre o
   roundtrip do LVIII **e** o cofre cifrado de caminho explícito.
2. `tests/test_hud_memory_extensions.py::test_ui_wires_compact_mode_status_and_memory_actions`
   — grep no `ui.py` monolito do LVI (`Ctrl+Shift+M` etc.); o LVIII usa o
   pacote `gui/` com `ui_look`. Substituído por checagem da fiação atual
   (`JarvisUI`/`MainWindow`, getters de compacto, export/import). A
   persistência do modo compacto e o export/import seguem cobertos pelos
   outros testes do arquivo.

## Correções que a suíte mesclada expôs (e o LVIII não tinha)

Rodar os 14 testes do LVI contra a base LVIII achou problemas reais dos
dois lados; todos foram corrigidos no código, não no teste:

- **Deadlock de memória (LVIII):** `memory_manager._lock` era um `Lock`
  comum, mas helpers aninham (`import_memory`/`remember` seguram o cadeado e
  chamam `load_memory`/`save_memory`) — travava para sempre. Virou `RLock`.
- **CSRF no dashboard (LVIII):** POST cross-origin com token válido passava
  (200). Portado do LVI: `_csrf_ok` (Origin/Referer/Sec-Fetch-Site) nos
  POSTs, `_audit` sem segredos (nunca loga texto/token) e o endpoint
  `POST /api/stop-all` que faltava.
- **Confirmação burlável (LVIII):** portado do LVI — `force=True` sempre
  exige o clique humano mesmo no modo irrestrito, bypass não-forçado é
  logado, `disable_unrestricted()` e `cancel_pending()` (Stop All).
- **Segredos no log (LVIII):** `main.py` imprimia args/resultados de
  ferramenta crus; agora tudo passa por `_tool_log_safe` (sanitize/redact do
  `core/residential_vision`). Idem `_report` da pipeline, que logava texto
  de exceção com `api_key=` — agora redigido via `failover.redact_probe_text`.
- **Voz de reserva na pipeline (LVI):** `tts_fallback` portado para o
  `PipelineEngine` do LVIII (só troca se falhar antes do primeiro PCM; depois
  do primeiro chunk duplicaria a fala) + construção na factory `_make`.
- **Doctor no console cp1252 (LVIII):** emoji no relatório virava
  `status=failed`; stdout reconfigurado para UTF-8 no plugin.
- **`bsdiff4`:** dependência do delta de update do LVI; entrou em
  `requirements-optional.txt`.

Adaptações de teste adicionais (só onde o teste prendia a arquitetura
antiga): concorrência do `secure_config` (store padrão é o JSON do LVIII —
ver acima), pin do OpenCV (`<7` no LVIII para o mediapipe; a intenção
"contrib-only" segue assertada) e o grep da overlay residencial no `ui.py`
monolito (substituído pela superfície real do plugin no LVIII).

Resultado da validação: 24 arquivos de teste passam isolados; descoberta
real de plugins: **153 válidos, 0 inválidos**; `gui/` com hash idêntico ao
LVIII de origem. O `FailoverLLM` para LLM foi mesclado como módulo testado
(`providers/failover.py`), mas a fiação na factory `_make` ficou de fora —
no LVIII a troca de modelo vive na escada do `core/gemini`, e trocar isso
exige teste de integração próprio.

## Como rodar

Ambiente já criado em `.venv` (Python 3.12, `setup.py` com exit 0,
incl. Playwright). `.\iniciar.bat` ou `.\.venv\Scripts\python.exe -u main.py`.
Na primeira abertura, cole sua chave Gemini no painel SETUP — o instalador
antigo não tinha `api_keys.json` separado (ficava dentro do `.exe`), então
não há chave para migrar; sua memória (`memory/cache.json`) e a
`.jarvis.key` foram preservadas.
