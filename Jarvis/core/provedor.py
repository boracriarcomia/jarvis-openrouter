"""Ponte entre o JARVIS e o OpenRouter.

O JARVIS original conversa direto com o Google Gemini. Nesta versão modificada,
quando a chave informada é do OpenRouter (começa com ``sk-or-``), as mesmas
chamadas passam por este arquivo:

* conversa por voz  -> wss://openrouter.ai/api/alpha/realtime
* texto e imagens   -> https://openrouter.ai/api/v1/chat/completions
* criar imagens     -> https://openrouter.ai/api/v1/images

Com uma chave do Google, tudo continua funcionando como no projeto original.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import mimetypes
import os
import re
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

PREFIXO = "sk-or-"
CONFIG = Path(__file__).resolve().parent.parent / "config" / "openrouter.json"

MODELO_TEXTO = "google/gemini-3.7-flash"
MODELO_TEXTO_LEVE = "google/gemini-3.1-flash-lite"
MODELO_IMAGEM = "google/gemini-3.1-flash-image"
LIMITE_ARQUIVO = 20 * 1024 * 1024
TAXA = 24000  # todos os modelos aceitam e devolvem PCM de 24 kHz

_VOZES_GOOGLE = ("Puck", "Charon", "Kore", "Fenrir", "Aoede", "Leda", "Orus", "Schedar", "Zubenelgenubi")
_VOZES_OPENAI = ("marin", "cedar", "ash", "ballad", "coral", "echo", "sage", "shimmer", "verse", "alloy")

# Só entram modelos que conversam por voz, aceitam as ferramentas do JARVIS e
# usam o mesmo protocolo. Preços conferidos no OpenRouter em 30/12/2026.
MODELOS_VOZ: tuple[dict[str, Any], ...] = (
    {"id": "google/gemini-live-1", "nome": "Gemini Live 1", "empresa": "Google",
     "vozes": _VOZES_GOOGLE, "preco": "Econômico: cobra pelo uso"},
    {"id": "google/gemini-3.8-live", "nome": "Gemini 3.8 Live", "empresa": "Google",
     "vozes": _VOZES_GOOGLE, "preco": "Econômico: cobra pelo uso"},
    {"id": "google/gemini-4-live", "nome": "Gemini 4 Live", "empresa": "Google",
     "vozes": _VOZES_GOOGLE, "preco": "Econômico: cobra pelo uso"},
    {"id": "openai/gpt-realtime-2.1-mini", "nome": "GPT Realtime 2.1 Mini", "empresa": "OpenAI",
     "vozes": _VOZES_OPENAI, "preco": "Intermediário: cobra pelo uso"},
    {"id": "openai/gpt-realtime-2.1", "nome": "GPT Realtime 2.1", "empresa": "OpenAI",
     "vozes": _VOZES_OPENAI, "preco": "Mais caro: cobra pelo uso"},
    {"id": "x-ai/grok-voice", "nome": "Grok Voice", "empresa": "xAI",
     "vozes": ("Ara", "Rex", "Sal", "Eve", "Leo"),
     "preco": "US$ 0,08 por minuto ligado, mesmo em silêncio"},
    {"id": "elevenlabs/realtime-v1-mini", "nome": "Realtime v1 Mini", "empresa": "ElevenLabs",
     "vozes": (), "preco": "US$ 0,08 por minuto ligado, mesmo em silêncio"},
    {"id": "qwen/qwen3.8-omni-flash-realtime", "nome": "Qwen 3.8 Omni Flash", "empresa": "Alibaba",
     "vozes": (), "preco": "Econômico: cobra pelo uso"},
)
MODELO_VOZ_PADRAO = MODELOS_VOZ[0]["id"]


def _base_http() -> str:
    return os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api").rstrip("/")


def _base_ws() -> str:
    return re.sub(r"^http", "ws", _base_http())


def chave_openrouter(chave: str | None) -> bool:
    return str(chave or "").strip().startswith(PREFIXO)


def usando_openrouter() -> bool:
    return chave_openrouter(os.environ.get("GEMINI_API_KEY"))


# ── Preferências (nunca guardam a chave) ────────────────────────────────────

def ler_config() -> dict[str, Any]:
    try:
        dados = json.loads(CONFIG.read_text(encoding="utf-8"))
        return dados if isinstance(dados, dict) else {}
    except Exception:
        return {}


def salvar_config(**mudancas: Any) -> None:
    dados = {**ler_config(), **mudancas}
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    CONFIG.write_text(json.dumps(dados, indent=2, ensure_ascii=False), encoding="utf-8")


def modelo_voz() -> str:
    return str(os.environ.get("OPENROUTER_LIVE_MODEL") or ler_config().get("modelo_voz") or MODELO_VOZ_PADRAO)


def info_modelo(modelo: str | None = None) -> dict[str, Any]:
    alvo = modelo or modelo_voz()
    for item in MODELOS_VOZ:
        if item["id"] == alvo:
            return item
    return {"id": alvo, "nome": alvo.split("/")[-1], "empresa": alvo.split("/")[0], "vozes": (), "preco": ""}


def voz_escolhida(modelo: str | None = None) -> str:
    """Devolve uma voz que existe no modelo, ou vazio para usar a padrão dele."""
    vozes = info_modelo(modelo)["vozes"]
    salva = str(ler_config().get("voz") or "").lower()
    for voz in vozes:
        if voz.lower() == salva:
            return voz
    return vozes[0] if vozes else ""


# ── Erros ───────────────────────────────────────────────────────────────────

class ErroOpenRouter(RuntimeError):
    """Falha com texto pronto para mostrar. ``fatal`` = repetir não resolve."""

    def __init__(self, mensagem: str, codigo: int | str | None = None, fatal: bool = False):
        super().__init__(mensagem)
        self.code = codigo
        self.fatal = fatal


class SessaoEncerrada(ErroOpenRouter):
    """A conversa terminou sem erro (troca de voz, limite de tempo)."""


_POR_STATUS = {
    400: ("O OpenRouter recusou o pedido. Troque o modelo de voz.", True),
    401: ("A chave do OpenRouter não foi aceita. Confira se copiou inteira.", True),
    402: ("Falta saldo no OpenRouter. A conversa por voz precisa de cerca de US$ 1 livre na conta.", True),
    403: ("Esta chave não tem permissão para a conversa por voz no OpenRouter.", True),
    404: ("Este modelo não está disponível no OpenRouter agora. Escolha outro.", True),
    429: ("Muitos pedidos seguidos no OpenRouter (429). Vou tentar de novo em instantes.", False),
}


def _detalhe(corpo: Any) -> str:
    try:
        if isinstance(corpo, (bytes, bytearray)):
            corpo = corpo.decode("utf-8", "replace")
        dados = json.loads(corpo) if isinstance(corpo, str) else corpo
        erro = dados.get("error", dados)
        return str(erro.get("message") or "")[:200] if isinstance(erro, dict) else str(erro)[:200]
    except Exception:
        return ""


def _erro_http(status: int, corpo: Any = "") -> ErroOpenRouter:
    texto, fatal = _POR_STATUS.get(status, (f"O OpenRouter está com problema ({status}).", False))
    detalhe = _detalhe(corpo)
    if status == 403 and "limit" in detalhe.lower():
        texto = "O limite de gasto desta chave acabou. Aumente o limite no OpenRouter."
    return ErroOpenRouter(f"{texto} [{detalhe}]" if detalhe else texto, status, fatal)


# ── Chave ───────────────────────────────────────────────────────────────────

def validar_chave(chave: str, espera: float = 12.0) -> tuple[bool, str]:
    """Confere a chave sem gastar créditos."""
    import requests

    cabecalho = {"Authorization": f"Bearer {chave.strip()}"}
    try:
        r = requests.get(f"{_base_http()}/v1/key", headers=cabecalho, timeout=espera)
    except requests.RequestException:
        return False, "Não consegui falar com o OpenRouter. Confira a internet e tente de novo."
    if r.status_code != 200:
        return False, str(_erro_http(r.status_code))
    dados = (r.json() or {}).get("data") or {}
    resta = dados.get("limit_remaining")
    if isinstance(resta, (int, float)) and resta <= 0:
        return False, "O limite de gasto desta chave acabou. Aumente o limite no OpenRouter."
    try:
        r = requests.get(f"{_base_http()}/alpha/realtime/models", headers=cabecalho, timeout=espera)
    except requests.RequestException:
        return True, "Chave do OpenRouter confirmada."
    if r.status_code == 403:
        return False, _POR_STATUS[403][0]
    if r.status_code == 200:
        ids = [m.get("id") for m in (r.json() or {}).get("data", []) if isinstance(m, dict)]
        salvar_config(disponiveis=[i for i in ids if i])
    return True, "Chave do OpenRouter confirmada."


def modelos_disponiveis() -> list[dict[str, Any]]:
    liberados = ler_config().get("disponiveis") or []
    lista = [m for m in MODELOS_VOZ if not liberados or m["id"] in liberados]
    return lista or list(MODELOS_VOZ)


# ── Texto, imagens e arquivos ───────────────────────────────────────────────

def _modelo_texto(modelo: str) -> str:
    cfg = ler_config()
    nome = str(modelo or "").removeprefix("models/")
    if "/" in nome:
        return nome
    if "lite" in nome:
        return str(cfg.get("modelo_texto_leve") or MODELO_TEXTO_LEVE)
    return str(cfg.get("modelo_texto") or MODELO_TEXTO)


def _parte_binaria(dados: bytes, mime: str, nome: str = "arquivo") -> dict[str, Any]:
    if len(dados) > LIMITE_ARQUIVO:
        raise ErroOpenRouter("Arquivo grande demais para enviar pelo OpenRouter (limite de 20 MB).", 413, True)
    b64 = base64.b64encode(dados).decode("ascii")
    mime = (mime or "application/octet-stream").lower()
    if mime.startswith("image/"):
        return {"type": "image_url", "image_url": {"url": f"data:{mime};base64,{b64}"}}
    if mime.startswith("audio/"):
        formato = {"mpeg": "mp3", "mp3": "mp3", "x-wav": "wav", "mp4": "m4a", "x-m4a": "m4a"}.get(
            mime.split("/")[1].split(";")[0], mime.split("/")[1].split(";")[0])
        return {"type": "input_audio", "input_audio": {"data": b64, "format": formato}}
    if mime.startswith("video/"):
        return {"type": "video_url", "video_url": {"url": f"data:{mime};base64,{b64}"}}
    return {"type": "file", "file": {"filename": nome, "file_data": f"data:{mime};base64,{b64}"}}


def _partes(conteudo: Any) -> list[dict[str, Any]]:
    """Converte os formatos do Google (texto, Part, dict, imagem PIL) para o OpenRouter."""
    if conteudo is None:
        return []
    if isinstance(conteudo, str):
        return [{"type": "text", "text": conteudo}]
    if isinstance(conteudo, (list, tuple)):
        return [p for item in conteudo for p in _partes(item)]
    if isinstance(conteudo, ArquivoLocal):
        return [_parte_binaria(conteudo.dados, conteudo.mime_type, conteudo.display_name)]
    if isinstance(conteudo, dict):
        if "parts" in conteudo:
            return _partes(conteudo["parts"])
        if "text" in conteudo:
            return _partes(str(conteudo["text"]))
        binario = conteudo.get("inline_data") or conteudo
        dados = binario.get("data")
        if dados is not None:
            if isinstance(dados, str):
                dados = base64.b64decode(dados)
            return [_parte_binaria(bytes(dados), binario.get("mime_type", ""))]
        raise TypeError("Conteúdo não reconhecido para o OpenRouter.")
    if getattr(conteudo, "parts", None):
        return _partes(list(conteudo.parts))
    if getattr(conteudo, "text", None):
        return _partes(conteudo.text)
    binario = getattr(conteudo, "inline_data", None)
    if binario is not None and getattr(binario, "data", None):
        return [_parte_binaria(bytes(binario.data), binario.mime_type or "")]
    if hasattr(conteudo, "save") and hasattr(conteudo, "mode"):  # imagem PIL
        buf = io.BytesIO()
        conteudo.save(buf, format="PNG")
        return [_parte_binaria(buf.getvalue(), "image/png")]
    raise TypeError(f"Conteúdo não reconhecido para o OpenRouter: {type(conteudo).__name__}")


def _campo(config: Any, nome: str) -> Any:
    return config.get(nome) if isinstance(config, dict) else getattr(config, nome, None)


def _texto_de(valor: Any) -> str:
    return "\n".join(p["text"] for p in _partes(valor) if p.get("type") == "text")


def _postar(caminho: str, chave: str, corpo: dict[str, Any], espera: float) -> dict[str, Any]:
    import requests

    try:
        r = requests.post(f"{_base_http()}{caminho}", json=corpo, timeout=espera,
                          headers={"Authorization": f"Bearer {chave}"})
    except requests.Timeout as exc:
        raise ErroOpenRouter("O OpenRouter demorou demais para responder.", "timeout") from exc
    except requests.RequestException as exc:
        raise ErroOpenRouter("Não consegui falar com o OpenRouter. Confira a internet.", "rede") from exc
    if r.status_code != 200:
        raise _erro_http(r.status_code, r.text)
    dados = r.json()
    if dados.get("error"):
        raise ErroOpenRouter(_detalhe(dados) or "O modelo não respondeu.", (dados["error"] or {}).get("code"))
    return dados


def _resposta(texto: str) -> SimpleNamespace:
    parte = SimpleNamespace(text=texto, inline_data=None)
    return SimpleNamespace(text=texto, parts=[parte],
                           candidates=[SimpleNamespace(content=SimpleNamespace(parts=[parte]))])


def gerar_conteudo(chave: str, modelo: str, conteudo: Any, config: Any = None, sistema: Any = None):
    if _campo(config, "tools"):
        # A busca do Google não existe aqui. O JARVIS já tem uma busca gratuita
        # como reserva e passa a usá-la quando recebe este aviso.
        raise ErroOpenRouter("Busca do Google indisponível no OpenRouter; usando a busca gratuita.", "sem_busca")
    mensagens = []
    sistema = sistema or _campo(config, "system_instruction")
    if sistema:
        mensagens.append({"role": "system", "content": _texto_de(sistema)})
    mensagens.append({"role": "user", "content": _partes(conteudo)})
    corpo: dict[str, Any] = {"model": _modelo_texto(modelo), "messages": mensagens}
    if _campo(config, "response_mime_type") == "application/json":
        corpo["response_format"] = {"type": "json_object"}
    for origem, destino in (("temperature", "temperature"), ("max_output_tokens", "max_tokens")):
        valor = _campo(config, origem)
        if valor is not None:
            corpo[destino] = valor
    dados = _postar("/v1/chat/completions", chave, corpo, 180)
    escolha = (dados.get("choices") or [{}])[0]
    texto = (escolha.get("message") or {}).get("content") or ""
    if isinstance(texto, list):
        texto = "".join(str(p.get("text") or "") for p in texto if isinstance(p, dict))
    return _resposta(texto)


class ArquivoLocal:
    """Imita o arquivo enviado ao Google; aqui ele segue junto com a pergunta."""

    def __init__(self, caminho: Any):
        origem = Path(caminho)
        if origem.stat().st_size > LIMITE_ARQUIVO:
            raise ErroOpenRouter("Arquivo grande demais para enviar pelo OpenRouter (limite de 20 MB).", 413, True)
        self.name = self.display_name = origem.name
        self.mime_type = mimetypes.guess_type(origem.name)[0] or "application/octet-stream"
        self.dados = origem.read_bytes()
        self.state = SimpleNamespace(name="ACTIVE")


class _Arquivos:
    def __init__(self):
        self._itens: dict[str, ArquivoLocal] = {}

    def upload(self, file=None, path=None, **_):
        item = ArquivoLocal(file or path)
        self._itens[item.name] = item
        return item

    def get(self, name: str):
        return self._itens[name]

    def delete(self, name: str):
        self._itens.pop(name, None)


class ClienteOpenRouter:
    """Mesmos métodos do ``genai.Client`` que o JARVIS usa."""

    def __init__(self, api_key: str):
        self._chave = api_key.strip()
        self.files = _Arquivos()
        self.models = SimpleNamespace(generate_content=self._gerar, list=lambda: [])
        self.interactions = SimpleNamespace(create=self._imagem)
        self.aio = SimpleNamespace(live=SimpleNamespace(connect=self._conectar))

    def _gerar(self, *, model: str, contents: Any, config: Any = None):
        return gerar_conteudo(self._chave, model, contents, config)

    def _imagem(self, *, model: str = "", input: str = "", response_format: dict | None = None, **_):
        pedido = {"model": str(ler_config().get("modelo_imagem") or MODELO_IMAGEM), "prompt": input}
        proporcao = (response_format or {}).get("aspect_ratio")
        if proporcao:
            pedido["aspect_ratio"] = proporcao
        dados = _postar("/v1/images", self._chave, pedido, 180)
        item = (dados.get("data") or [{}])[0]
        b64 = item.get("b64_json") or ""
        if not b64 and str(item.get("url") or "").startswith("data:"):
            b64 = item["url"].split(",", 1)[1]
        return SimpleNamespace(output_image=SimpleNamespace(data=b64) if b64 else None, candidates=[])

    def _conectar(self, *, model: str = "", config: Any = None):
        return ConexaoVoz(self._chave, modelo_voz(), config)


class ModeloGenerativo:
    """Mesmo uso do antigo ``google.generativeai.GenerativeModel``."""

    def __init__(self, model_name: str = "", system_instruction: Any = None, generation_config: Any = None, **_):
        self._modelo, self._sistema, self._config = model_name, system_instruction, generation_config

    def generate_content(self, contents: Any, generation_config: Any = None, **_):
        return gerar_conteudo(os.environ.get("GEMINI_API_KEY", "").strip(), self._modelo, contents,
                              generation_config or self._config, self._sistema)


# ── Conversa por voz ────────────────────────────────────────────────────────

_custo_trava = threading.Lock()
_custo = {"fechado": 0.0, "atual": 0.0}


def custo_total() -> float:
    """Custo em dólar informado pelo OpenRouter desde que o programa abriu (só voz)."""
    with _custo_trava:
        return _custo["fechado"] + _custo["atual"]


def _simples(valor: Any) -> Any:
    if hasattr(valor, "model_dump"):
        return valor.model_dump(exclude_none=True, mode="json")
    return valor


_CHAVES_ESQUEMA = {"any_of": "anyOf", "min_items": "minItems", "max_items": "maxItems",
                   "min_length": "minLength", "max_length": "maxLength"}


def _esquema(valor: Any, dentro_de_campos: bool = False) -> Any:
    """Troca os tipos do Google (OBJECT, STRING) pelos do JSON Schema (object, string)."""
    if isinstance(valor, list):
        return [_esquema(v) for v in valor]
    if not isinstance(valor, dict):
        return valor
    saida = {}
    for nome, v in valor.items():
        if dentro_de_campos:
            saida[nome] = _esquema(v)
        elif nome == "type" and isinstance(v, str):
            saida[nome] = v.lower()
        elif nome == "properties":
            saida[nome] = _esquema(v, True)
        elif nome == "property_ordering":
            continue
        else:
            saida[_CHAVES_ESQUEMA.get(nome, nome)] = v if nome in ("enum", "required", "description") else _esquema(v)
    return saida


def _ferramentas(config: Any) -> list[dict[str, Any]]:
    lista = []
    for grupo in _campo(config, "tools") or []:
        grupo = _simples(grupo)
        for f in _campo(grupo, "function_declarations") or []:
            f = _simples(f)
            parametros = _esquema(f.get("parameters") or f.get("parameters_json_schema") or {})
            parametros.setdefault("type", "object")
            parametros.setdefault("properties", {})
            lista.append({"type": "function", "name": f["name"],
                          "description": f.get("description") or "", "parameters": parametros})
    return lista


class _Reamostrador:
    """Converte o áudio do microfone para 24 kHz sem estalos entre os blocos."""

    def __init__(self):
        self._taxa = 0
        self._resto = None
        self._pos = 0.0

    def converter(self, dados: bytes, taxa: int) -> bytes:
        if taxa == TAXA or not dados:
            return dados
        import numpy as np

        novo = np.frombuffer(dados[: len(dados) // 2 * 2], dtype="<i2").astype(np.float32)
        if taxa != self._taxa or self._resto is None:
            self._taxa, self._pos = taxa, 0.0
            bloco = novo
        else:
            bloco = np.concatenate([self._resto, novo])
        if len(bloco) < 2:
            self._resto = bloco
            return b""
        passo = taxa / TAXA
        pontos = np.arange(self._pos, len(bloco) - 1, passo)
        saida = np.interp(pontos, np.arange(len(bloco)), bloco)
        proximo = (pontos[-1] + passo) if len(pontos) else self._pos
        self._resto, self._pos = bloco[-1:], proximo - (len(bloco) - 1)
        return np.clip(np.rint(saida), -32768, 32767).astype("<i2").tobytes()


def _evento(*, audio: bytes | None = None, falou: str = "", ouviu: str = "",
            fim: bool = False, interrompido: bool = False, chamadas: list | None = None):
    """Monta o objeto no formato que o JARVIS já lê do Google."""
    turno = None
    if audio:
        turno = SimpleNamespace(parts=[SimpleNamespace(
            text=None, inline_data=SimpleNamespace(data=audio, mime_type=f"audio/pcm;rate={TAXA}"))])
    conteudo = None
    if audio or falou or ouviu or fim or interrompido:
        conteudo = SimpleNamespace(
            model_turn=turno,
            output_transcription=SimpleNamespace(text=falou) if falou else None,
            input_transcription=SimpleNamespace(text=ouviu) if ouviu else None,
            turn_complete=fim, interrupted=interrompido)
    ferramentas = SimpleNamespace(function_calls=chamadas) if chamadas else None
    return SimpleNamespace(server_content=conteudo, tool_call=ferramentas, data=audio)


class ConexaoVoz:
    """``async with`` que abre a conversa e devolve a :class:`SessaoVoz`."""

    def __init__(self, chave: str, modelo: str, config: Any):
        self._chave, self._modelo, self._config = chave, modelo, config
        self._sessao: SessaoVoz | None = None

    async def __aenter__(self) -> "SessaoVoz":
        from websockets.asyncio.client import connect
        from websockets.exceptions import InvalidStatus, WebSocketException

        url = f"{_base_ws()}/alpha/realtime?model={self._modelo}"
        try:
            ws = await connect(url, additional_headers={"Authorization": f"Bearer {self._chave}"},
                               max_size=None, open_timeout=20)
        except InvalidStatus as exc:
            raise _erro_http(exc.response.status_code, exc.response.body or b"") from None
        except (OSError, TimeoutError, WebSocketException) as exc:
            raise ErroOpenRouter("Não consegui abrir a conversa no OpenRouter. Confira a internet.",
                                 type(exc).__name__) from None
        self._sessao = SessaoVoz(ws, self._modelo, self._config)
        try:
            await self._sessao._preparar()
        except BaseException:
            await self._sessao.close()
            raise
        return self._sessao

    async def __aexit__(self, *_):
        if self._sessao:
            await self._sessao.close()


class SessaoVoz:
    def __init__(self, ws: Any, modelo: str, config: Any):
        self._ws, self.modelo, self._config = ws, modelo, config
        # Os modelos do Google continuam sozinhos depois de uma ferramenta.
        self._google = modelo.startswith("google/")
        self._fila: asyncio.Queue = asyncio.Queue()
        self._audio = _Reamostrador()
        self._tarefas: list[asyncio.Task] = []
        self._respondendo = False
        self._respondendo_desde = 0.0
        self._pedido_pendente = False
        self._falas = 0
        self._fala_da_ferramenta = 0
        self._chamadas: dict[str, dict[str, Any]] = {}
        self._entregues: set[str] = set()
        self._legenda = ""
        self._ultimo_erro: dict[str, Any] = {}
        self._ultimo_envio = time.monotonic()
        self._fechando = False

    # ── preparação ──
    def _ajustes(self) -> dict[str, Any]:
        entrada: dict[str, Any] = {
            "format": {"type": "audio/pcm", "rate": TAXA},
            "turn_detection": {"type": "server_vad", "silence_duration_ms": 500},
        }
        if self.modelo.startswith("openai/"):
            entrada["transcription"] = {"model": "gpt-transcribe"}
        elif self.modelo.startswith(("google/", "x-ai/", "elevenlabs/")):
            entrada["transcription"] = {}
        saida: dict[str, Any] = {"format": {"type": "audio/pcm", "rate": TAXA}}
        voz = voz_escolhida(self.modelo)
        if voz:
            saida["voice"] = voz
        sessao: dict[str, Any] = {
            "type": "realtime",
            "instructions": _texto_de(_campo(self._config, "system_instruction") or ""),
            "output_modalities": ["audio"],
            "audio": {"input": entrada, "output": saida},
        }
        ferramentas = _ferramentas(self._config)
        if ferramentas:
            sessao["tools"] = ferramentas
            sessao["tool_choice"] = "auto"
        return sessao

    async def _preparar(self) -> None:
        """Configura e só libera a conversa depois da confirmação do modelo."""
        sessao = self._ajustes()
        for _ in range(4):
            await self._enviar({"type": "session.update", "session": sessao})
            recusa = await self._esperar_confirmacao()
            if recusa is None:
                break
            if not _remover_campo(sessao, str(recusa.get("param") or "")):
                raise ErroOpenRouter(f"O modelo recusou a configuração: {recusa.get('message', '')}"[:260],
                                     recusa.get("code"), True)
        else:
            raise ErroOpenRouter("O modelo recusou a configuração. Escolha outro modelo de voz.", "config", True)
        self._tarefas = [asyncio.create_task(self._ler()), asyncio.create_task(self._manter_viva())]

    async def _esperar_confirmacao(self) -> dict[str, Any] | None:
        from websockets.exceptions import ConnectionClosed

        fim = time.monotonic() + 12
        while True:
            try:
                bruto = await asyncio.wait_for(self._ws.recv(), max(0.1, fim - time.monotonic()))
            except TimeoutError:
                return None  # alguns modelos não confirmam; a conversa segue
            except ConnectionClosed as exc:
                raise self._fechamento(exc) from None
            evento = json.loads(bruto)
            if evento.get("type") == "session.updated":
                return None
            if evento.get("type") == "error":
                erro = evento.get("error") or {}
                self._ultimo_erro = erro
                if erro.get("code") == "session_option_ignored":
                    continue
                return erro
            self._anotar_custo(evento)

    # ── envio ──
    async def _enviar(self, evento: dict[str, Any]) -> None:
        from websockets.exceptions import ConnectionClosed

        try:
            await self._ws.send(json.dumps(evento, ensure_ascii=False))
        except ConnectionClosed as exc:
            raise self._fechamento(exc) from None
        self._ultimo_envio = time.monotonic()

    async def _pedir_resposta(self) -> None:
        if self._respondendo and time.monotonic() - self._respondendo_desde < 60:
            self._pedido_pendente = True
            return
        self._respondendo, self._respondendo_desde = True, time.monotonic()
        await self._enviar({"type": "response.create"})

    async def send_client_content(self, *, turns: Any = None, turn_complete: bool = True) -> None:
        partes = []
        for p in _partes(turns):
            if p["type"] == "text":
                partes.append({"type": "input_text", "text": p["text"]})
            elif p["type"] == "image_url":
                partes.append({"type": "input_image", "image_url": p["image_url"]["url"]})
        if partes:
            await self._enviar({"type": "conversation.item.create",
                                "item": {"type": "message", "role": "user", "content": partes}})
        if turn_complete:
            await self._pedir_resposta()

    async def send_realtime_input(self, *, media: Any = None, audio: Any = None, **_) -> None:
        item = media if media is not None else audio
        dados = item.get("data") if isinstance(item, dict) else getattr(item, "data", None)
        mime = str((item.get("mime_type") if isinstance(item, dict) else getattr(item, "mime_type", "")) or "")
        taxa = re.search(r"rate=(\d+)", mime)
        pcm = self._audio.converter(bytes(dados or b""), int(taxa.group(1)) if taxa else 16000)
        if pcm:
            await self._enviar({"type": "input_audio_buffer.append",
                                "audio": base64.b64encode(pcm).decode("ascii")})

    async def send_tool_response(self, *, function_responses: Any) -> None:
        lista = function_responses if isinstance(function_responses, (list, tuple)) else [function_responses]
        for r in lista:
            r = _simples(r)
            saida = _campo(r, "response")
            await self._enviar({"type": "conversation.item.create", "item": {
                "type": "function_call_output", "call_id": _campo(r, "id"),
                "output": json.dumps(saida, ensure_ascii=False, default=str)}})
        # Se a pessoa já começou outra fala, o modelo responde à fala nova.
        if not self._google and self._falas == self._fala_da_ferramenta:
            await self._pedir_resposta()

    async def _manter_viva(self) -> None:
        """Com o microfone mudo, um silêncio curto evita que a conversa caia."""
        while True:
            await asyncio.sleep(5)
            if time.monotonic() - self._ultimo_envio > 40:
                try:
                    await self._enviar({"type": "input_audio_buffer.append",
                                        "audio": base64.b64encode(bytes(TAXA // 5)).decode("ascii")})
                except ErroOpenRouter:
                    return

    # ── recebimento ──
    async def receive(self):
        while True:
            item = await self._fila.get()
            if isinstance(item, BaseException):
                self._fila.put_nowait(item)  # quem perguntar de novo recebe o mesmo fim
                raise item
            yield item

    async def _ler(self) -> None:
        from websockets.exceptions import ConnectionClosed

        try:
            while True:
                try:
                    evento = json.loads(await self._ws.recv())
                except (ValueError, TypeError):
                    continue
                await self._tratar(evento)
        except ConnectionClosed as exc:
            self._fila.put_nowait(self._fechamento(exc))
        except asyncio.CancelledError:
            self._fila.put_nowait(SessaoEncerrada("Conversa encerrada.", "fechada"))
            raise
        except ErroOpenRouter as exc:
            self._fila.put_nowait(exc)
        except Exception as exc:
            self._fila.put_nowait(ErroOpenRouter(f"Falha ao ler a conversa: {exc}", "leitura"))

    async def _tratar(self, e: dict[str, Any]) -> None:
        tipo = str(e.get("type") or "")
        if tipo in ("response.output_audio.delta", "response.audio.delta"):
            self._fila.put_nowait(_evento(audio=base64.b64decode(e.get("delta") or "")))
        elif tipo in ("response.output_audio_transcript.delta", "response.audio_transcript.delta"):
            self._juntar_legenda(str(e.get("delta") or ""))
        elif tipo == "response.created":
            self._respondendo, self._respondendo_desde = True, time.monotonic()
        elif tipo == "input_audio_buffer.speech_started":
            self._falas += 1
            self._pedido_pendente = False
            self._fila.put_nowait(_evento(interrompido=True))
        elif tipo == "conversation.item.input_audio_transcription.completed":
            texto = str(e.get("transcript") or "").strip()
            if texto:
                self._fila.put_nowait(_evento(ouviu=texto))
        elif tipo in ("response.output_item.added", "response.output_item.done"):
            item = e.get("item") or {}
            if item.get("type") == "function_call":
                self._guardar_chamada(item, e.get("response_id"), tipo.endswith("done"))
        elif tipo == "response.function_call_arguments.done":
            self._guardar_chamada(e, e.get("response_id"), True)
        elif tipo == "response.done":
            await self._fim_da_resposta(e.get("response") or {})
        elif tipo == "error":
            await self._erro(e.get("error") or {})
        else:
            self._anotar_custo(e)

    def _juntar_legenda(self, texto: str, final: bool = False) -> None:
        self._legenda += texto
        if final:
            corte = len(self._legenda)
        else:
            achados = list(re.finditer(r"[.!?…:;,]\s", self._legenda))
            corte = achados[-1].end() if achados else 0
            if not corte and len(self._legenda) > 60:
                corte = self._legenda.rfind(" ") + 1
        pronto, self._legenda = self._legenda[:corte].strip(), self._legenda[corte:]
        if pronto:
            self._fila.put_nowait(_evento(falou=pronto))

    def _guardar_chamada(self, dados: dict[str, Any], resposta: Any, completa: bool) -> None:
        cid = str(dados.get("call_id") or "")
        if not cid or cid in self._entregues:
            return
        c = self._chamadas.setdefault(cid, {"nome": "", "args": "", "resposta": resposta, "pronta": False})
        c["nome"] = str(dados.get("name") or c["nome"])
        c["resposta"] = resposta or c["resposta"]
        if completa:
            c["args"] = dados.get("arguments") or c["args"]
            c["pronta"] = True
        if self._google and c["pronta"] and c["nome"]:
            self._entregar([cid])

    def _entregar(self, ids: list[str]) -> None:
        chamadas = []
        for cid in ids:
            c = self._chamadas.pop(cid)
            self._entregues.add(cid)
            try:
                args = json.loads(c["args"] or "{}")
            except ValueError:
                args = {}
            chamadas.append(SimpleNamespace(id=cid, name=c["nome"], args=args if isinstance(args, dict) else {}))
        if chamadas:
            self._fala_da_ferramenta = self._falas
            self._fila.put_nowait(_evento(chamadas=chamadas))

    async def _fim_da_resposta(self, resposta: dict[str, Any]) -> None:
        self._respondendo = False
        self._juntar_legenda("", final=True)
        estado = resposta.get("status") or "completed"
        for item in resposta.get("output") or []:
            if item.get("type") == "function_call":
                self._guardar_chamada(item, resposta.get("id"), True)
        rid = resposta.get("id")
        ids = [cid for cid, c in self._chamadas.items()
               if c["pronta"] and c["nome"] and (not rid or not c["resposta"] or c["resposta"] == rid)]
        # O fim do turno vai antes: a ferramenta roda depois que a frase termina.
        self._fila.put_nowait(_evento(fim=True))
        if estado == "completed":
            self._entregar(ids)
        else:
            for cid in ids:
                self._chamadas.pop(cid, None)
            if estado == "failed":
                falha = ((resposta.get("status_details") or {}).get("error") or {}).get("message") or "sem detalhe"
                print(f"[OpenRouter] O modelo não conseguiu responder: {str(falha)[:200]}")
        if self._pedido_pendente:
            self._pedido_pendente = False
            await self._pedir_resposta()

    async def _erro(self, erro: dict[str, Any]) -> None:
        codigo = erro.get("code")
        self._ultimo_erro = erro
        if codigo == "session_option_ignored":
            return
        print(f"[OpenRouter] Aviso ({codigo}): {str(erro.get('message') or '')[:200]}")
        if codigo == "conversation_already_has_active_response":
            self._respondendo = self._pedido_pendente = True
        elif self._respondendo and codigo in ("unsupported_option", "invalid_item", "unsupported_event"):
            self._respondendo = False

    def _anotar_custo(self, e: dict[str, Any]) -> None:
        if e.get("type") == "openrouter.session.cost":
            try:
                valor = float(e.get("cost_dollars") or 0)
            except (TypeError, ValueError):
                return
            with _custo_trava:
                _custo["atual"] = max(_custo["atual"], valor)

    def _fechamento(self, exc: Any) -> ErroOpenRouter:
        quadro = getattr(exc, "rcvd", None)
        codigo = getattr(quadro, "code", 1006) or 1006
        motivo = str(getattr(quadro, "reason", "") or self._ultimo_erro.get("code") or "")
        if self._fechando or (codigo == 1000 and self._ultimo_erro.get("retryable") is not False):
            return SessaoEncerrada("Conversa encerrada.", motivo or codigo)
        if codigo == 1012 or motivo in ("max_session_duration", "idle_timeout", "reservation_expired", "server_restart"):
            return SessaoEncerrada("O OpenRouter renovou a conversa.", motivo or codigo)
        if motivo == "budget_exhausted":
            return ErroOpenRouter(_POR_STATUS[402][0], motivo, True)
        if codigo == 1008:
            detalhe = str(self._ultimo_erro.get("message") or motivo)[:200]
            return ErroOpenRouter(f"O OpenRouter encerrou a conversa: {detalhe}", motivo, motivo != "rate_limited")
        return ErroOpenRouter(f"A conversa caiu ({motivo or codigo}). Vou reconectar.", motivo or codigo)

    async def close(self) -> None:
        if self._fechando:
            return
        self._fechando = True
        try:
            await asyncio.wait_for(self._ws.close(), 5)
        except Exception:
            pass
        for t in self._tarefas:
            t.cancel()
        with _custo_trava:
            _custo["fechado"] += _custo["atual"]
            _custo["atual"] = 0.0


def _remover_campo(sessao: dict[str, Any], caminho: str) -> bool:
    """Tira da configuração o ajuste que o modelo recusou, para tentar sem ele."""
    nomes = [n for n in re.split(r"[.\[\]]+", caminho.removeprefix("session.")) if n]
    if not nomes or nomes[0] in ("instructions", "tools", "type"):
        return False
    alvo: Any = sessao
    for nome in nomes[:-1]:
        if not isinstance(alvo, dict) or nome not in alvo:
            return False
        if not isinstance(alvo[nome], dict):
            alvo.pop(nome)
            return True
        alvo = alvo[nome]
    return isinstance(alvo, dict) and alvo.pop(nomes[-1], None) is not None


# ── Portas de entrada usadas no lugar de ``google.genai`` ───────────────────

class _GenAI:
    """``from core.provedor import genai`` escolhe o serviço pela chave."""

    @staticmethod
    def Client(*args: Any, api_key: str | None = None, **kwargs: Any):
        if chave_openrouter(api_key or os.environ.get("GEMINI_API_KEY")):
            return ClienteOpenRouter(api_key or os.environ["GEMINI_API_KEY"])
        from google import genai as original

        return original.Client(*args, api_key=api_key, **kwargs)

    def __getattr__(self, nome: str):
        from google import genai as original

        return getattr(original, nome)


class _GenAIAntigo:
    """``from core.provedor import genai_antigo as genai`` (biblioteca antiga)."""

    @staticmethod
    def configure(*args: Any, api_key: str | None = None, **kwargs: Any) -> None:
        if not chave_openrouter(api_key):
            import google.generativeai as original

            original.configure(*args, api_key=api_key, **kwargs)

    @staticmethod
    def GenerativeModel(*args: Any, **kwargs: Any):
        if usando_openrouter():
            if args:
                kwargs.setdefault("model_name", args[0])
            return ModeloGenerativo(**kwargs)
        import google.generativeai as original

        return original.GenerativeModel(*args, **kwargs)

    def __getattr__(self, nome: str):
        import google.generativeai as original

        return getattr(original, nome)


genai = _GenAI()
genai_antigo = _GenAIAntigo()
