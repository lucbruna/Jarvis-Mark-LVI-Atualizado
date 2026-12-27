# Atualização automática completa (GitHub)

O JARVIS Mark-LVI pode verificar o repositório `lucbruna/Jarvis-Mark-LVI-Atualizado`
em segundo plano e, **sempre que houver alteração no GitHub**, aplicar a atualização
completa do código e reiniciar.

## Como ativar

Diga ao assistente: **"ative a atualização automática"** (ou `"auto update on"`).
Também é possível editar `config/api_keys.json`:

```json
{
  "auto_update": true,
  "auto_update_repo": "lucbruna/Jarvis-Mark-LVI-Atualizado",
  "auto_update_branch": "main",
  "auto_update_interval": 5,
  "auto_update_restart": true
}
```

Comandos de voz do plugin `jarvis_updater`:

| Comando | Efeito |
| --- | --- |
| `auto` com `mode=on` / `"ative a atualização automática"` | Ativa o verificador em segundo plano |
| `auto` com `mode=off` / `"desative a atualização automática"` | Desativa |
| `auto` com `mode=status` / `"status da atualização automática"` | Mostra configuração, SHA local e SHA do GitHub |
| `auto` com `mode=now` / `"atualize o jarvis do github agora"` | Verifica e aplica a atualização completa atrás do CONFIRM |

## O que a atualização faz

1. Consulta a API do GitHub (`/repos/<repo>/commits/<branch>`) a cada
   `auto_update_interval` minutos (padrão: 5) e compara o SHA com o instalado.
2. Quando o SHA muda:
   - faz backup de `config/` e `memory/` em `.auto_update_backups/update-<data>/`;
   - **checkout git**: cria a branch `backup/auto-update-<data>`, baixa a branch
     do GitHub por URL e faz `reset --hard` no ponto exato do GitHub. Se houver
     arquivos versionados editados localmente, a atualização é recusada para não
     destruir trabalho local;
   - **pasta sem git**: baixa o ZIP da branch, substitui todos os arquivos de
     código e remove apenas arquivos que pertenciam à versão anterior do GitHub,
     preservando plugins e dados pessoais.
3. Grava o SHA aplicado em `config/auto_update_state.json` e reinicia o JARVIS
   (quando `auto_update_restart` está ativo), sem causar loop de atualização.

Nenhuma chave de API, token, conversa ou plugin próprio é sobrescrito.
A atualização é **opt-in** (desativada por padrão).

> **Nota:** o repositório também contém `core/updater.py` (incremental, acionado
> manualmente pelo plugin `updater`). Ele não inicia automaticamente. Para
> atualização automática **completa** do Mark-LVI, use `core/auto_updater.py` /
> plugin `jarvis_updater` com `action: "auto"`.
