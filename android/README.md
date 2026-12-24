# JARVIS Mobile — núcleo Android independente

Este aplicativo é uma implementação separada do desktop PyQt6. O Android mantém seu próprio armazenamento SQLite e executa comandos locais básicos sem depender do PC.

## Recursos desta primeira base

- Interface Kivy vertical, adaptada a celular.
- Núcleo offline com data, hora e tarefas persistidas localmente.
- Reconhecimento de fala do Android em português (serviço de reconhecimento do dispositivo).
- Síntese de voz Android em português quando disponível.
- Nenhum comando de terminal arbitrário é executado pelo app.

## Construção

A compilação do APK é feita em ambiente Linux com Buildozer e Android SDK/NDK:

```bash
cd android
buildozer android debug
```

O artefato esperado será criado em `android/bin/`. A compilação e a execução em aparelho real ainda precisam ser validadas; não considerar este scaffold como APK testado.

## Limites desta etapa

O modo local cobre tarefas simples e persistentes. A integração com LLM online, sincronização segura com o desktop, notificações agendadas em segundo plano, permissões avançadas e automações nativas adicionais serão etapas próprias. O app não controla Windows quando o PC está desligado.
