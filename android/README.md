# JARVIS Mobile — núcleo Android independente

Este aplicativo é uma implementação separada do desktop PyQt6. O Android mantém seu próprio armazenamento SQLite e executa comandos locais básicos sem depender do PC.

## Recursos desta primeira base

- Interface Kivy vertical, adaptada a celular.
- Campo LUMEN renderizado por shader GLSL na GPU via Kivy RenderContext: topografia animada, fitas de luz, arcos orbitais, partículas móveis e geometria 3D procedural por ray marching/SDF (dois toros rotativos e núcleo esférico), com halo reativo ao toque e transições suaves dos estados de voz/IA.
- Renderização em uma superfície GPU por quadro, com atualização de uniforms a 30 FPS e pausa ao sair do app. O shader GLES 2.0 também é compilado em CI com `glslangValidator` para detectar erros de sintaxe antes do APK.
- Núcleo offline com data, hora e tarefas persistidas localmente.
- Reconhecimento de fala do Android em português (serviço de reconhecimento do dispositivo).
- Síntese de voz Android em português quando disponível.
- Nenhum comando de terminal arbitrário é executado pelo app.
- Integração opcional com serviços de IA compatíveis com OpenAI Chat Completions, usando HTTPS e chave digitada pelo usuário.
- A IA online roda em uma thread separada para não congelar a interface; tarefas, notas e lembretes reconhecidos continuam sendo tratados localmente primeiro.
- Agendamento nativo em `AlarmManager`, notificação local e restauração após reinicialização por `BOOT_COMPLETED` (implementação adicionada; ainda depende de build e teste físico). O agendamento usa `setAndAllowWhileIdle`, portanto o Android pode atrasar a entrega em economia de bateria.

## Construção

A compilação do APK é feita em ambiente Linux com Buildozer e Android SDK/NDK:

```bash
cd android
buildozer android debug
```

O artefato esperado será criado em `android/bin/`. O workflow `Android APK` também compila o APK em pull requests que alteram `android/` e publica o arquivo como artefato por 14 dias quando a compilação passa. A compilação e a execução em aparelho real ainda precisam ser validadas; não considerar este scaffold como APK testado.

## Build automatizado

No GitHub, abra a execução `Android APK` na aba Actions. Se os testes e a compilação passarem, baixe o artefato `jarvis-mobile-debug-apk`. O APK é de depuração e não é uma versão assinada para distribuição pública.

## Configurar IA online no aplicativo

1. Toque em **IA ONLINE**.
2. Informe um endpoint HTTPS compatível com `/v1/chat/completions`, o identificador do modelo e uma chave de API fornecida pelo seu provedor.
3. Toque em **CONECTAR**. A chave não é gravada no SQLite nem em arquivo; permanece apenas na memória da sessão do aplicativo e precisa ser informada novamente após encerrar o app.
4. Com a conexão configurada, comandos que o núcleo local ainda não reconhece são enviados ao serviço. Tarefas, notas, data, hora e lembretes locais continuam funcionando sem enviar esses comandos à nuvem.

A utilização pode gerar custos e está sujeita aos limites e à política de privacidade do provedor escolhido. Use apenas provedores confiáveis. O modo online requer internet; o núcleo local continua disponível sem ela.

## Limites desta etapa

O modo local cobre tarefas, notas e lembretes persistidos. O APK ainda precisa ser compilado e testado em aparelho real para confirmar permissões, notificações em segundo plano, comportamento após reinicialização e restrições específicas do fabricante. A sincronização segura com o desktop e automações nativas adicionais continuam como etapas próprias. A integração online foi implementada, mas ainda depende de validação com credenciais e provedor reais no aparelho. O app não controla Windows quando o PC está desligado.


## Ações nativas locais do Android

O núcleo móvel também reconhece um conjunto pequeno e explícito de ações locais:
- abrir WhatsApp, YouTube, Chrome, Câmera, Telefone, Mensagens e Configurações, quando instalados;
- abrir os painéis de Wi-Fi, Bluetooth, Tela, Som e Bateria;
- consultar a porcentagem da bateria.

Essas ações usam APIs Android via PyJNIus. O módulo não executa comandos shell, não dispara intents arbitrárias e não controla outros aplicativos por acessibilidade. Aplicativos fora da lista permitida continuam sem ação. Os testes usam um adaptador simulado; a execução real ainda precisa ser validada em aparelho Android.


## Execução em segundo plano e limites de energia

Em Android 13 (API 33) ou superior, o app solicita a permissão de notificações depois que a tela principal inicia. Os alarmes só são programados após a autorização; se ela for negada, os lembretes continuam salvos no SQLite, mas não geram notificações até a permissão ser concedida nas configurações do Android.

Os lembretes usam alarmes do Android e notificações do sistema, não um processo permanente com microfone aberto. Isso permite que o sistema entregue lembretes com o app fora da tela, sem manter o Jarvis acordado continuamente. O Android e o fabricante ainda podem atrasar alarmes durante economia de bateria; notificações também dependem da permissão do usuário. Após reiniciar, o receiver tenta restaurar os alarmes que estavam salvos no armazenamento privado do app. A entrega após reboot, após encerramento forçado e em modos de economia precisa ser testada em aparelhos reais.

Não habilitamos escuta contínua nem serviço de primeiro plano nesta etapa: isso exigiria consentimento explícito, notificação persistente, permissões adicionais e gestão cuidadosa de bateria e privacidade.


## Ligação segura opcional com o Jarvis Desktop

Foi adicionado o módulo experimental `jarvis_mobile.desktop_link.DesktopLink`, cliente do servidor remoto já existente em `dashboard/server.py`. Ele reutiliza o fluxo `/login` e `/api/command`; não cria um segundo servidor no PC.

- **Pré-requisito importante:** o servidor desktop atual vem com HTTPS desativado por padrão. Portanto, o endereço HTTP mostrado normalmente pelo painel não funciona neste cliente Android. Para habilitar a integração, o usuário precisa ativar `dashboard_https: true` na configuração local do desktop e reiniciar o Jarvis; o servidor então gera/usa o certificado local e atende HTTPS na porta 8001. Não alteramos nem copiamos `config/api_keys.json` neste PR.
- O endereço precisa ser HTTPS e deve apontar para a porta HTTPS configurada no desktop (normalmente 8001). HTTP é recusado deliberadamente.
- O pareamento usa o código temporário de 8 caracteres gerado no painel Remote Control do PC.
- Os comandos são cifrados com AES-256-GCM; a chave é derivada do código com PBKDF2-HMAC-SHA256 (200.000 iterações), compatível com o protocolo atual do desktop.
- O cliente não tenta descobrir o PC, abrir portas, alterar firewall ou encaminhar conexões pela internet. A conexão é iniciada manualmente e sob demanda.
- Ao encerrar a sessão, `close()` limpa o token e o código da memória do cliente. O código não é persistido em SQLite.
- O certificado HTTPS autoassinado do desktop precisa ser confiado pelo Android; não desabilitamos a validação TLS. A instalação/confiabilidade desse certificado no Android ainda é um passo manual e precisa ser validada no aparelho; se o sistema não confiar nele, o pareamento falhará de forma segura.
- A interface móvel agora tem o botão **PC**, com endereço HTTPS, código temporário, pareamento e opção de desconectar. O pareamento e o envio rodam em threads para não congelar a interface. O endereço fica apenas na memória desta sessão; token e código não são gravados em SQLite.
- Para enviar um comando ao Windows, use explicitamente o prefixo `no pc ` (por exemplo, `no pc abrir navegador`). Comandos sem esse prefixo continuam no núcleo local/IA online e não são encaminhados automaticamente.
- O app confirma apenas que o servidor desktop aceitou a mensagem na fila; isso não significa que a ação Windows terminou com sucesso. A confirmação de execução real ainda depende de retorno do executor, que será uma etapa posterior.
- Também depende de HTTPS habilitado no desktop e de o certificado ser confiável no Android. Não desabilitamos a validação TLS. Não considerar a integração pronta até o fluxo completo ser testado em dois aparelhos reais na mesma rede.

Se o PC estiver desligado, a conexão simplesmente falha com mensagem de indisponibilidade; tarefas, notas, lembretes e ações locais do Android continuam independentes.

## Renderização LUMEN

O palco visual usa um fragment shader GLSL executado pelo pipeline gráfico do Kivy. Além do campo de luz, ele calcula geometria 3D procedural por ray marching de funções de distância assinada (SDF): dois anéis toroidais rotativos e um núcleo esférico, com perspectiva e profundidade. Não é uma malha poligonal 3D nem uma projeção holográfica física. O shader usa o caminho OpenGL ES 2.0 compatível com Android e limite fixo de iterações para manter o custo previsível. A compilação do shader em CI e do APK não substitui a validação de desempenho e imagem em diferentes GPUs e aparelhos; essa verificação física continua pendente.


## Ferramentas da IA online no Android

A IA online pode solicitar ferramentas estruturadas pelo protocolo OpenAI Chat Completions (incluindo provedores compatíveis como Gemini). O aplicativo executa as solicitações por uma allowlist local e devolve o resultado ao modelo antes de produzir a resposta final.

Ferramentas expostas nesta etapa:
- abrir somente WhatsApp, YouTube, Chrome, Câmera, Telefone, Mensagens e Configurações;
- abrir painéis de Wi-Fi, Bluetooth, Tela, Som e Bateria;
- consultar o nível da bateria;
- criar/listar tarefas locais;
- salvar anotações e listar lembretes locais.

O executor valida nome, campos, tipos, limites e valores permitidos; não existe ferramenta de shell, acesso arbitrário a arquivos, controle irrestrito de outros apps ou execução de intents fornecidas pelo modelo. A IA só deve afirmar sucesso após receber o retorno da ferramenta. A chamada ao provedor e a execução permanecem em thread de trabalho; a sincronização de lembretes retorna à thread da interface. A compatibilidade real de chamadas de ferramentas depende do provedor/modelo escolhido e ainda precisa ser confirmada no aparelho com uma chave válida.
