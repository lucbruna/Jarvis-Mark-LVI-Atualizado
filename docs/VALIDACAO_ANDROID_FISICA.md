# Validação física Android (Fase 1–3)

Checklist para validar o núcleo móvel em aparelho real. **Não marque como concluído sem evidência no dispositivo.**

## Pré-requisitos
- ADB instalado (`adb version`) e aparelho com depuração USB ativa.
- APK/debug instalado (`android/` buildozer) ou `python android/main.py` em ambiente compatível.
- PC com Jarvis desktop rodando e dashboard acessível na LAN (HTTPS).

## 1) Conectividade / Gemini / SSL
- [ ] App abre sem crash (splash → UI).
- [ ] Configurar chave Gemini e enviar prompt simples; confirmar resposta.
- [ ] Sem internet: app continua em modo local (tarefas/lembretes/hora) sem travar.
- [ ] Erro de rede/SSL mostra mensagem segura (sem vazar chave/token).

## 2) Voz / microfone / TTS
- [ ] Permissão de microfone solicitada uma vez e tratada quando negada.
- [ ] STT reconhece comando em pt-BR (ambiente silencioso e ruidoso).
- [ ] TTS fala resposta; interrupção/barge-in funciona (se habilitado).
- [ ] Fone Bluetooth: entrada/saída selecionadas corretamente.

## 3) Independência local
- [ ] Criar/listar/concluir tarefa offline.
- [ ] Criar/listar/cancelar lembrete; notificação dispara no horário.
- [ ] Fechar e reabrir app: tarefas/lembretes persistem.

## 4) Android ↔ PC
- [ ] `/api/discovery` responde no PC (`curl -k https://IP:8001/api/discovery`).
- [ ] Parear pelo código de 8 caracteres; rejeitar código errado (sem vazar detalhe).
- [ ] Enviar comando "no pc ..." e ver status: queued → dispatching/submitted → completed/failed.
- [ ] Resposta final aparece no app.
- [ ] Notificação de conclusão chega com app em segundo plano.
- [ ] Foreground service ativo durante comando longo; app não é morto pelo SO (observar bateria/Doze).
- [ ] PC desligado/desconectado: app mostra modo local/offline e não trava.

## 5) Coleta de evidência (ADB)
```powershell
adb devices -l
adb logcat -d | Select-String -Pattern "jarvis|python|DesktopCommand|Gemini|SSL|Exception" | Select-Object -Last 120
adb shell dumpsys activity services | Select-String -Pattern "jarvis|DesktopCommand"
adb shell dumpsys notification --noredact | Select-String -Pattern "jarvis|Jarvis"
```

Anexe: modelo do aparelho, Android versão, logs filtrados, screenshot/vídeo curto do fluxo PC↔Android.