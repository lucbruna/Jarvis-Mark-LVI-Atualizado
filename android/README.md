# JARVIS Mobile — núcleo Android independente

Este aplicativo é uma implementação separada do desktop PyQt6. O Android mantém seu próprio armazenamento SQLite e executa comandos locais básicos sem depender do PC.

## Recursos desta primeira base

- Interface Kivy vertical, adaptada a celular.
- Núcleo offline com data, hora e tarefas persistidas localmente.
- Reconhecimento de fala do Android em português (serviço de reconhecimento do dispositivo).
- Síntese de voz Android em português quando disponível.
- Nenhum comando de terminal arbitrário é executado pelo app.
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

## Limites desta etapa

O modo local cobre tarefas, notas e lembretes persistidos. O APK ainda precisa ser compilado e testado em aparelho real para confirmar permissões, notificações em segundo plano, comportamento após reinicialização e restrições específicas do fabricante. A integração com LLM online, sincronização segura com o desktop e automações nativas adicionais continuam como etapas próprias. O app não controla Windows quando o PC está desligado.
