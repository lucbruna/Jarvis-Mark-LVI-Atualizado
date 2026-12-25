# Visão e Segurança Residencial (câmeras Wi-Fi / IP / ONVIF)

Módulo independente e **opt-in** para integrar câmeras da rede local ao JARVIS,
sem exigir GPU nem modelos locais pesados.

## O que faz

| Recurso | Onde |
| --- | --- |
| Cadastro por IP, URL RTSP/HTTP ou descoberta ONVIF (WS-Discovery) | `core/residential_vision.py` |
| Teste de conexão (resolução, latência, backend) e snapshot JPEG | `core/residential_vision.py` |
| Gerenciador de múltiplas câmeras + prévia ao vivo + feed de eventos | `ResidentialVisionOverlay` em `ui.py` |
| Detecção leve de movimento (MOG2) e pessoas (HOG) com cooldown | `EventDetector` em `core/residential_vision.py` |
| Vigilância em segundo plano, log de eventos e anúncio por voz/HUD | `ResidentialMonitor`, `main.py::_on_security_event` |
| Comandos de voz e ferramentas do assistente | `plugins/residential_vision.py` |
| Testes dedicados (sem câmera física) | `tests/test_residential_vision.py` |

## Como usar

1. Abra o painel pelo botão **📷 HOME SECURITY** no menu de configurações ou
   pelo atalho **Ctrl+Shift+C**.
2. Clique em **DESCOBRIR ONVIF** (opcional) ou preencha apelido, tipo
   (`ip`, `rtsp`, `onvif`), IP/URL, porta, usuário e senha → **ADICIONAR**.
3. **TESTAR** verifica o fluxo e mostra resolução/latência; **PRÉVIA: ON**
   exibe o vídeo ao vivo; **SNAPSHOT** salva uma imagem em `JarvisSecurity/`.
4. **INICIAR VIGILÂNCIA** liga o monitoramento opt-in. Eventos aparecem no HUD,
   no log de atividades e são anunciados por voz (configurável em
   `Configurações de plugins → Visão e Segurança Residencial`).

Também é possível comandar por voz: *"listar as câmeras de casa"*, *"testar a
câmera do portão"*, *"descobrir câmeras ONVIF"*, *"eventos das câmeras"*,
*"iniciar vigilância residencial"*, *"parar vigilância residencial"*.

## Segurança

- **Somente LAN, IP pinado:** o hostname é resolvido uma única vez, IPv4-mapped
  IPv6 é normalizado e o IP validado é gravado na URL usada pelo OpenCV,
  impedindo DNS rebinding entre a validação e a abertura do stream. Endereços
  não especificados (`0.0.0.0`, `::`), multicast, broadcast, link-local
  (`169.254.0.0/16`, incluindo metadados `169.254.169.254`), NAT64 e intervalos
  reservados são bloqueados mesmo com CIDR customizado (`allowed_subnets`).
  Essa política é aplicada em teste, snapshot, prévia, monitor e abertura.
- **Credenciais separadas e cifradas:** `usuário` e `senha` ficam em campos
  próprios, e a senha é cifrada com Fernet (`cryptography`, em
  `requirements.txt`) ou DPAPI no Windows. Se uma URL antiga continha
  `user:pass@` ou token na query, a configuração é migrada automaticamente na
  primeira leitura: a URL salva fica sem credenciais, a senha vai para
  `password_enc` e a query sensível para `url_enc` cifrado. A chave local fica
  em `config/.residential_key` com permissões restritas; arquivos, chave e
  snapshots estão no `.gitignore`.
- **Nunca expostas:** senhas, tokens e URLs com credenciais são removidos de
  logs (inclusive argumentos de ferramentas em `main.py`), mensagens de erro,
  lista de câmeras da UI e respostas ao modelo.
- **Desligado por padrão:** nenhuma câmera é aberta e nenhum pacote ONVIF é
  enviado até o usuário agir explicitamente. HUD e plugin compartilham uma
  única instância de `ResidentialMonitor`; câmeras offline entram em backoff
  exponencial e aparecem como `offline` no painel.

## Desempenho

OpenCV em CPU com frame reduzido a 320×240 para análise, HOG a cada ~2 s e
intervalo configurável (padrão 1,5 s). Abertura e leitura usam timeouts
explícitos (`CAP_PROP_OPEN_TIMEOUT_MSEC` / `READ_TIMEOUT_MSEC`) e a prévia roda
fora da thread da interface, de modo que câmeras offline não travam o HUD. Se o
OpenCV tiver suporte a CUDA, o backend é reportado na interface, mas **nenhuma
GPU é exigida**. Modelos de visão em nuvem não são chamados automaticamente,
preservando privacidade e custo. Erros e logs mascaram usuário, senha, caminho
do stream e tokens de query (`/<stream>`).

## Compatibilidade com câmeras iCSee / X6-WEQ e cuidados ONVIF

- O nome do aplicativo (ex.: iCSee) não garante RTSP nem ONVIF: variam conforme
  fabricante, modelo OEM e firmware. Confirme no menu do dispositivo se ONVIF
  está habilitado e se a verificação de senha ONVIF está ativa.
- Unidades identificadas como X6-WEQ podem corresponder à família Xiongmai
  XM530V200 / IPG-X6M-WEQ; a documentação pública lista ONVIF, mas isso não
  comprova que todo firmware OEM exponha o serviço ou a mesma URL RTSP.
- Não exponha portas RTSP/ONVIF diretamente à internet; para acesso remoto use
  VPN. Não instale firmware de terceiros ou de outro OEM/modelo.
- A Xiongmai publicou em 2026 avisos sobre autenticação ONVIF e exposição de
  credenciais RTSP via `GetStreamUri` em uma compilação específica. Sem
  confirmação do fabricante para a sua build, não classifique a unidade como
  vulnerável nem corrigida: este módulo exige cadastro explícito e nunca registra
  URIs retornadas por serviços ONVIF em logs ou texto de resposta.
