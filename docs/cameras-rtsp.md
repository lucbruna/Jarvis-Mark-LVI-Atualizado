# Câmeras IP no JARVIS — primeira etapa (RTSP)

Esta etapa adiciona uma camada isolada para abrir e administrar streams RTSP/RTSPS
de câmeras IP. Ela não altera a sessão de voz, o HUD ou as permissões existentes.

## Compatibilidade com iCSee

- iCSee é a plataforma/aplicativo usado por diferentes fabricantes e versões OEM;
  o nome do aplicativo, sozinho, não garante RTSP ou ONVIF.
- Há modelos iCSee de 6 MP/PTZ anunciados com ONVIF, mas isso deve ser confirmado
  no código exato do modelo e no firmware da unidade instalada.
- Para o JARVIS, a primeira rota é RTSP/RTSPS na rede local. ONVIF poderá ser usado
  para descoberta e obtenção de perfis/URLs quando o dispositivo realmente oferecer
  o serviço e credenciais compatíveis.
- Câmeras Wi-Fi ou cabeadas de qualquer fabricante são compatíveis nesta etapa
  somente se expuserem um endereço RTSP/RTSPS acessível pela rede local.
- Descoberta ONVIF, seleção automática de perfil e integração visual ficam para
  uma etapa posterior; não são anunciadas como prontas nesta entrega.

## API de desenvolvimento

    from cameras import CameraManager
    manager = CameraManager()
    camera = manager.add("Entrada", "rtsp://usuario:senha@192.168.1.20:554/stream1")
    camera.connect()
    frame = camera.read()  # frame OpenCV ou None
    manager.close_all()

O endereço é mantido apenas no objeto em memória. Não grave URI, usuário ou senha
em logs, mensagens de erro, histórico do assistente ou arquivos de configuração.
A interface definitiva deverá guardar credenciais com proteção do sistema
operacional e solicitar autorização antes de habilitar acesso remoto.

## Dependências e desempenho

OpenCV já faz parte de requirements.txt. O módulo o importa sob demanda e não
precisa de CUDA nem de GPU dedicada. Cada câmera ativa consome rede, memória e CPU;
comece com substream de baixa resolução/bitrate quando o fabricante oferecer essa
opção.

## Limitações desta etapa

- Sem descoberta ONVIF automática.
- Sem cadastro visual no HUD/painel.
- Sem gravação contínua, alertas, reconhecimento de pessoas ou análise por IA.
- O acesso fora da rede local exige configuração segura de VPN/rede; não exponha
  diretamente a porta RTSP à internet.
- O funcionamento real depende do modelo, firmware, URL RTSP, usuário/senha e
  regras do roteador.

## Identificação X6-WEQ e cuidados de segurança

Uma unidade identificada no iCSee como X6-WEQ, com identificador de dispositivo
000807D8, corresponde à família de módulos Xiongmai XM530V200 / IPG-X6M-WEQ.
A documentação pública do módulo lista ONVIF, mas isso não comprova que todo
firmware OEM exponha o serviço nem que a URL RTSP seja idêntica entre fabricantes.

Antes de ativar ONVIF:
- confirmar no menu do dispositivo se ONVIF está habilitado e se a verificação
  de senha ONVIF está ativada;
- usar credenciais próprias e não reutilizar ou registrar a senha do app;
- não expor portas RTSP/ONVIF diretamente à internet; usar VPN para acesso remoto;
- não instalar firmware de terceiros nem firmware destinado a outro OEM/modelo.

A Xiongmai publicou avisos em 2026 para uma compilação específica
XM530V200_X6-WEQ_8M V5.00.R02.000807D8.10010.346624.S.ONVIF 21.06,
relacionados à autenticação ONVIF e à exposição de credenciais RTSP via
GetStreamUri. O número de compilação informado pelo usuário é
V5.00.R02.000807D8.10010.346824.0000010, portanto não é uma correspondência
literal com a versão citada no aviso. Não classificar essa unidade como vulnerável
ou corrigida sem confirmação do fabricante. A integração deverá exigir
autenticação ONVIF e evitar registrar URIs retornadas pelo serviço.
