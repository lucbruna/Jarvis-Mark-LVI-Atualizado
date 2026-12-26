"""Ferramentas do JARVIS: lista fechada, argumentos validados, sem shell."""
from __future__ import annotations

import threading
import unicodedata
from datetime import datetime

APPS = {
    "whatsapp": "WhatsApp", "youtube": "YouTube", "chrome": "Chrome",
    "camera": "Câmera", "telefone": "Telefone", "mensagens": "Mensagens",
    "configuracoes": "Configurações",
}
PAINEIS = {"wifi": "Wi-Fi", "bluetooth": "Bluetooth", "tela": "Tela", "som": "Som", "bateria": "Bateria"}
PACOTES = {
    "whatsapp": ("com.whatsapp", "com.whatsapp.w4b"),
    "youtube": ("com.google.android.youtube",),
    "chrome": ("com.android.chrome",),
}
ACOES = {
    "wifi": ("android.settings.WIFI_SETTINGS",),
    "bluetooth": ("android.settings.BLUETOOTH_SETTINGS",),
    "tela": ("android.settings.DISPLAY_SETTINGS",),
    "som": ("android.settings.SOUND_SETTINGS",),
    "bateria": ("android.intent.action.POWER_USAGE_SUMMARY", "android.settings.BATTERY_SAVER_SETTINGS"),
}
# nome: (descrição, {argumento: regra}); regra = tupla de valores aceitos ou tamanho máximo
FERRAMENTAS = {
    "abrir_app": ("Abre um dos aplicativos permitidos.", {"app": tuple(APPS)}),
    "abrir_configuracao": ("Abre um painel de configurações do Android.", {"painel": tuple(PAINEIS)}),
    "nivel_bateria": ("Consulta o nível da bateria do aparelho.", {}),
    "criar_tarefa": ("Cria uma tarefa na memória local.", {"descricao": 500}),
    "listar_tarefas": ("Lista as tarefas pendentes.", {}),
    "salvar_anotacao": ("Salva uma anotação na memória local.", {"conteudo": 2000}),
    "consultar_lembretes": ("Consulta os lembretes ativos.", {}),
}
ABRE_TELA = ("abrir_app", "abrir_configuracao")
PRIVADAS = ("listar_tarefas", "consultar_lembretes")
MAX_CHAMADAS = 5


class Recusada(ValueError):
    pass


class Privado(str):
    """Resposta com dados locais: aparece na tela, mas não volta para a IA."""


def declaracoes() -> list:
    saida = []
    for nome, (descricao, args) in FERRAMENTAS.items():
        item = {"name": nome, "description": descricao}
        if args:
            props = {}
            for chave, regra in args.items():
                props[chave] = {"type": "STRING"}
                if isinstance(regra, tuple):
                    props[chave]["enum"] = list(regra)
            item["parameters"] = {"type": "OBJECT", "properties": props, "required": list(args)}
        saida.append(item)
    return saida


def validar(nome, args):
    if not isinstance(nome, str) or nome not in FERRAMENTAS:
        raise Recusada("comando desconhecido")
    regras = FERRAMENTAS[nome][1]
    args = {} if args is None else args
    if not isinstance(args, dict) or set(args) != set(regras):
        raise Recusada("argumentos inválidos")
    limpo = {}
    for chave, regra in regras.items():
        valor = args[chave]
        if not isinstance(valor, str):
            raise Recusada("argumento deve ser texto")
        valor = "".join(c for c in valor if c in "\n\t" or unicodedata.category(c)[0] != "C").strip()
        if isinstance(regra, tuple):
            if valor not in regra:
                raise Recusada("valor não permitido")
        elif not 0 < len(valor) <= regra:
            raise Recusada("texto vazio ou longo demais")
        limpo[chave] = valor
    return nome, limpo


class Android:
    """Somente Intents fixos; nenhum texto do usuário ou da IA vira Intent."""

    @staticmethod
    def _classes():
        from jnius import autoclass
        return (autoclass("android.content.Intent"),
                autoclass("org.kivy.android.PythonActivity").mActivity)

    def _iniciar(self, intents):
        erro = None
        for intent in intents:
            try:
                self._classes()[1].startActivity(intent)
                return
            except Exception as exc:
                erro = exc
        raise RuntimeError(str(erro))

    def abrir_app(self, app):
        Intent = self._classes()[0]
        if app in PACOTES:
            intents = []
            for pacote in PACOTES[app]:
                intent = Intent(Intent.ACTION_MAIN)
                intent.addCategory(Intent.CATEGORY_LAUNCHER)
                intent.setPackage(pacote)
                intents.append(intent)
        elif app == "camera":
            intents = [Intent("android.media.action.STILL_IMAGE_CAMERA")]
        elif app == "telefone":
            intents = [Intent(Intent.ACTION_DIAL)]
        elif app == "mensagens":
            intents = [Intent.makeMainSelectorActivity(Intent.ACTION_MAIN, "android.intent.category.APP_MESSAGING")]
        else:
            intents = [Intent("android.settings.SETTINGS")]
        self._iniciar(intents)

    def abrir_configuracao(self, painel):
        Intent = self._classes()[0]
        self._iniciar([Intent(acao) for acao in ACOES[painel]])

    def bateria(self):
        from jnius import autoclass
        Intent, activity = self._classes()
        filtro = autoclass("android.content.IntentFilter")(Intent.ACTION_BATTERY_CHANGED)
        estado = activity.registerReceiver(None, filtro)
        nivel, escala = estado.getIntExtra("level", -1), estado.getIntExtra("scale", -1)
        if nivel < 0 or escala <= 0:
            raise RuntimeError("leitura indisponível")
        return round(nivel * 100 / escala)


class Executor:
    def __init__(self, engine, android=None):
        self.engine = engine
        self.android = android or Android()

    def _sql(self, sql, params=()):
        conexao = self.engine._connect()
        try:
            with conexao:
                return [dict(linha) for linha in conexao.execute(sql, params).fetchall()]
        finally:
            conexao.close()

    def executar(self, nome, args=None) -> str:
        nome, args = validar(nome, args)
        try:
            return getattr(self, "_" + nome)(**args)
        except Exception as exc:
            print("[Jarvis Mobile] ferramenta", nome, exc)
            return "Não consegui executar essa ação neste aparelho."

    def executar_lote(self, chamadas) -> str:
        """Valida tudo antes de executar; um item inválido recusa o lote inteiro."""
        try:
            if not 0 < len(chamadas) <= MAX_CHAMADAS:
                raise Recusada("quantidade de ações inválida")
            validas = [validar(c.get("name"), c.get("args")) for c in chamadas]
            if sum(nome in ABRE_TELA for nome, _ in validas) > 1:
                raise Recusada("abra uma tela por vez")
        except Recusada as exc:
            return "Ação recusada: %s. Nada foi executado." % exc
        validas.sort(key=lambda item: item[0] in ABRE_TELA)  # abrir tela por último
        texto = "\n".join(self.executar(nome, args) for nome, args in validas)
        return Privado(texto) if any(n in PRIVADAS for n, _ in validas) else texto

    def _abrir_app(self, app):
        try:
            self.android.abrir_app(app)
        except RuntimeError:
            return "Não consegui abrir %s. Verifique se está instalado." % APPS[app]
        return "Abrindo %s." % APPS[app]

    def _abrir_configuracao(self, painel):
        self.android.abrir_configuracao(painel)
        return "Abrindo as configurações de %s." % PAINEIS[painel]

    def _nivel_bateria(self):
        return "A bateria está em %d por cento." % self.android.bateria()

    def _criar_tarefa(self, descricao):
        self._sql("INSERT INTO tasks(description, created_at) VALUES (?, ?)",
                  (descricao, datetime.now().isoformat(timespec="seconds")))
        return "Tarefa criada: %s" % descricao

    def _listar_tarefas(self):
        linhas = self._sql("SELECT id, description FROM tasks WHERE done = 0 ORDER BY id LIMIT 30")
        if not linhas:
            return "Você não tem tarefas pendentes."
        return "Tarefas pendentes:\n" + "\n".join("%d. %s" % (l["id"], l["description"]) for l in linhas)

    def _salvar_anotacao(self, conteudo):
        self._sql("INSERT INTO notes(content, created_at) VALUES (?, ?)",
                  (conteudo, datetime.now().isoformat(timespec="seconds")))
        return "Anotação salva neste celular."

    def _consultar_lembretes(self):
        linhas = self._sql("SELECT id, message, due_at FROM reminders WHERE dismissed = 0 ORDER BY due_at LIMIT 30")
        if not linhas:
            return "Você não tem lembretes ativos."
        return "Lembretes:\n" + "\n".join("%d. %s (%s)" % (
            l["id"], l["message"], l["due_at"][:16].replace("T", " ")) for l in linhas)


# ---------- comandos locais (sem internet) ----------
def _dobrar(texto):
    sem = unicodedata.normalize("NFKD", texto)
    return " ".join("".join(c for c in sem if not unicodedata.combining(c)).casefold()
                    .replace("wi-fi", "wifi").split()).rstrip(".!?")


def comando_local(texto):
    """Só frases exatas da lista; o resto retorna None e segue o fluxo normal."""
    t = _dobrar(texto)
    if t in ("nivel da bateria", "status da bateria", "como esta a bateria", "porcentagem da bateria"):
        return "nivel_bateria", {}
    verbo, _, resto = t.partition(" ")
    if verbo not in ("abrir", "abra", "iniciar", "inicie", "mostrar", "mostre"):
        return None
    for prefixo in ("o aplicativo ", "o app ", "aplicativo ", "app ", "as ", "o ", "a "):
        if resto.startswith(prefixo):
            resto = resto[len(prefixo):]
            break
    for prefixo in ("configuracoes de ", "configuracoes do ", "configuracoes da ", "configuracoes "):
        if resto.startswith(prefixo):
            painel = resto[len(prefixo):]
            painel = {"display": "tela"}.get(painel, painel)
            return ("abrir_configuracao", {"painel": painel}) if painel in PAINEIS else None
    app = {"navegador": "chrome"}.get(resto, resto)
    return ("abrir_app", {"app": app}) if app in APPS else None
