# Atualização automática incremental — MARK LVI

Quando há uma atualização no GitHub (`main` ou GitHub Release), o Mark LVI
verifica e aplica **somente a diferença**, sem baixar o aplicativo inteiro a
cada vez. A verificação roda em segundo plano ao abrir o programa e depois a
cada 24 horas; quando offline, não gera erro nem bloqueia o uso.

## Como funciona em cada instalação

### 1. Instalação por código-fonte (`git clone`) — modo deste PC

`core/updater.py` detecta que a pasta é um clone git e:

1. Consulta o HEAD de `origin/main` (`git ls-remote`, com fallback para a API
   pública do repositório) e compara com o commit local.
2. Se houver commit novo, executa `git fetch origin main` (baixa apenas os
   objetos novos) e `git merge --ff-only origin/main`.
3. Roda `python -m pip install -r requirements.txt` **somente se**
   `requirements.txt` mudou entre os dois commits. O cache do pip reaproveita
   os pacotes já instalados e baixa apenas o que foi acrescentado ou alterado.

**Segurança do trabalho local:** se existir qualquer alteração em arquivo
rastreado, a atualização automática **não é aplicada** e o log avisa. O
atualizador nunca executa `git reset --hard`, `git clean` nem `git checkout -f`.
Alterações não rastreadas (por exemplo `config/api_keys.json`) são ignoradas e
preservadas.

### 2. Executável empacotado (`Mark-LVI.exe`, Nuitka / Inno Setup)

O workflow `.github/workflows/release.yml` publica, junto ao exe e ao
instalador, dois assets adicionais:

- `update-manifest.json`: versão, tag, SHA-256 e tamanho do exe novo, mais uma
  lista `deltas` com os patches disponíveis.
- `patch-<sha12-antigo>-<sha12-novo>.bin`: patch binário **bsdiff4** gerado a
  partir de cada uma das até 5 releases anteriores.

Ao atualizar, o app calcula o SHA-256 do exe em execução, escolhe o patch cujo
`from` coincide com esse hash e `to` coincide com o manifesto, baixa **apenas
esse patch**, reconstrói o exe novo em memória com `bsdiff4.patch` e confere o
SHA-256 resultante antes de substituir o arquivo. A troca do exe em uso é
agendada por um script `.bat` temporário que aguarda o processo encerrar e
reinicia o aplicativo.

Se não existir patch para a versão instalada (ex.: primeira release ou exe
modificado manualmente), o atualizador faz fallback para o download do exe
completo e também valida o SHA-256. O instalador Inno Setup, quando executado
sobre uma instalação existente, já compara arquivos e reaproveita os iguais,
preservando `config\` e `memory\`.

## Política e configuração

Por padrão a aplicação é automática: aplica a diferença em segundo plano,
registra o resultado no log do HUD e pede reinício para carregar o código novo
(necessário porque o processo já em memória não troca módulos em execução).

Para apenas ser avisado sem aplicar, crie `config/updater.json` (ignorado pelo
git):

```json
{
  "auto_apply": false,
  "check_interval_hours": 24
}
```

Com `auto_apply: false`, o app baixa/verifica a disponibilidade e escreve no
log, mas não altera arquivos; a aplicação fica manual.

### Comandos manuais

```powershell
python -m core.updater --status   # modo, repo, última verificação
python -m core.updater --check    # consulta GitHub sem alterar nada
python -m core.updater --apply    # aplica a atualização incremental
```

Também é possível usar o plugin `updater` por voz/painel:
`status`, `check`, `apply` ("verificar atualizações", "atualizar o Jarvis").

## Segurança e limitações

- O repositório monitorado é fixo: `lucbruna/Jarvis-Mark-LVI-Atualizado`
  (`core/updater.REPO`). URLs de download vêm da API do GitHub e o conteúdo
  baixado é conferido por SHA-256 antes de qualquer substituição.
- Nenhuma chave de API, senha de câmera ou token é gravado no
  `update-manifest.json`, no `config/updater.json` nem nos logs do HUD.
- Até a primeira tag `v*` ser publicada não existem releases nem patches
  delta; nesse cenário o modo código-fonte usa `git` e o modo exe usa o
  fallback completo.
- A verificação depende de rede; sem internet o updater permanece silencioso e
  o aplicativo continua funcionando normalmente.
