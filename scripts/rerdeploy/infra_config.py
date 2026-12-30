"""Leitura da configuração do fluxo de deploy hospedada no ``rer-infra`` (privado).

Lê, só com GET, o mapeamento de imagens e a lista de logins autorizados do DSP
(decisão 25) pela API de contents do GitHub, com o token do GitHub_App_Automacao.
O token chega por parâmetro (ou pela variável de ambiente ``GH_TOKEN`` no cliente
padrão) e nunca entra em URL, log ou mensagem de erro.

Segurança: o repositório é público e os arquivos lidos são privados. Nenhuma
exceção deste módulo carrega o conteúdo dos arquivos nem logins; as mensagens
trazem só o caminho e o tipo do erro.

A validação de estrutura abaixo é mínima. Quando existir o schema JSON do
mapeamento (tarefa 5.1), a validação completa passa a ser dele.
"""

from __future__ import annotations

import os
import urllib.error
import urllib.request
from typing import Any, Callable, Mapping, Protocol

import yaml

REPOSITORIO_INFRA = "Rural-Environmental-Registry/rer-infra"
CAMINHO_MAPEAMENTO_DSP = "dsp/deploy-config/mapeamento.yaml"
CAMINHO_AUTORIZADOS_DSP = "dsp/deploy-config/autorizados.yaml"
REF_PADRAO = "main"
URL_API = "https://api.github.com"
VERSAO_ESQUEMA = 1
PINS_VALIDOS = frozenset({"digest", "newTag"})


class ErroInfraConfig(Exception):
    """Erro de leitura ou de estrutura. A mensagem nunca contém o conteúdo lido."""


class RespostaHttp(Protocol):
    """Resposta mínima exigida do cliente HTTP."""

    status: int
    corpo: bytes


class ClienteHttp(Protocol):
    """Cliente injetável. Só GET; o token é responsabilidade do cliente."""

    def get(self, url: str, cabecalhos: Mapping[str, str]) -> RespostaHttp: ...


class _Resposta:
    def __init__(self, status: int, corpo: bytes) -> None:
        self.status = status
        self.corpo = corpo


class ClienteUrllib:
    """Cliente padrão (urllib). O token vai só no cabeçalho Authorization."""

    def __init__(self, token: str | None = None, timeout: float = 30.0) -> None:
        self._token = token if token is not None else os.environ.get("GH_TOKEN", "")
        self._timeout = timeout

    def get(self, url: str, cabecalhos: Mapping[str, str]) -> RespostaHttp:
        if not url.startswith(URL_API + "/"):
            raise ErroInfraConfig("url fora da API do GitHub")
        todos = dict(cabecalhos)
        if self._token:
            todos["Authorization"] = f"Bearer {self._token}"
        pedido = urllib.request.Request(url, headers=todos, method="GET")
        try:
            with urllib.request.urlopen(pedido, timeout=self._timeout) as r:  # noqa: S310
                return _Resposta(r.status, r.read())
        except urllib.error.HTTPError as e:
            return _Resposta(e.code, b"")
        except (urllib.error.URLError, TimeoutError, OSError):
            raise ErroInfraConfig("falha de rede ao consultar a API do GitHub") from None


def ler_arquivo(
    cliente: ClienteHttp,
    repositorio: str,
    caminho: str,
    ref: str = REF_PADRAO,
) -> str:
    """Devolve o texto do arquivo ``caminho`` de ``repositorio`` na ``ref`` (GET de contents)."""
    url = f"{URL_API}/repos/{repositorio}/contents/{caminho}?ref={ref}"
    cabecalhos = {
        "Accept": "application/vnd.github.raw",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    resposta = cliente.get(url, cabecalhos)
    if resposta.status != 200:
        raise ErroInfraConfig(f"{caminho}: leitura falhou (HTTP {resposta.status})")
    try:
        return resposta.corpo.decode("utf-8")
    except UnicodeDecodeError:
        raise ErroInfraConfig(f"{caminho}: conteúdo não é UTF-8") from None


def _yaml_como_dict(texto: str, nome: str) -> dict[str, Any]:
    try:
        dados = yaml.safe_load(texto)
    except yaml.YAMLError:
        # Sem encadear: a mensagem do PyYAML pode trazer trechos do conteúdo.
        raise ErroInfraConfig(f"{nome}: YAML inválido") from None
    if not isinstance(dados, dict):
        raise ErroInfraConfig(f"{nome}: estrutura inválida (esperado um mapa)")
    return dados


def _validar_cabecalho(dados: Mapping[str, Any], nome: str) -> None:
    if dados.get("versao_esquema") != VERSAO_ESQUEMA or isinstance(dados.get("versao_esquema"), bool):
        raise ErroInfraConfig(f"{nome}: versao_esquema inválida")
    produto = dados.get("produto")
    if not isinstance(produto, str) or not produto.strip():
        raise ErroInfraConfig(f"{nome}: produto inválido")


def carregar_mapeamento(texto: str) -> dict[str, Any]:
    """Valida a estrutura mínima do Mapeamento_Central e devolve o dicionário."""
    nome = "mapeamento"
    dados = _yaml_como_dict(texto, nome)
    _validar_cabecalho(dados, nome)
    imagens = dados.get("imagens")
    if not isinstance(imagens, dict) or not imagens:
        raise ErroInfraConfig(f"{nome}: imagens ausente ou vazio")
    for chave, item in imagens.items():
        if not isinstance(chave, str) or not chave.strip() or not isinstance(item, dict):
            raise ErroInfraConfig(f"{nome}: entrada de imagens inválida")
        if item.get("pin") not in PINS_VALIDOS:
            raise ErroInfraConfig(f"{nome}: pin inválido em imagens")
        if not isinstance(item.get("automatico"), bool):
            raise ErroInfraConfig(f"{nome}: automatico deve ser booleano em imagens")
    return dados


def carregar_autorizados(texto: str) -> frozenset[str]:
    """Valida a lista ``time_autorizado_dtp`` e devolve os logins em minúsculas."""
    nome = "autorizados"
    dados = _yaml_como_dict(texto, nome)
    _validar_cabecalho(dados, nome)
    logins = dados.get("time_autorizado_dtp")
    if not isinstance(logins, list) or not logins:
        raise ErroInfraConfig(f"{nome}: time_autorizado_dtp ausente ou vazio")
    normalizados = set()
    for login in logins:
        if not isinstance(login, str) or not login.strip():
            raise ErroInfraConfig(f"{nome}: login inválido na lista")
        normalizados.add(login.strip().lower())
    return frozenset(normalizados)


def autor_autorizado(login: str, autorizados: frozenset[str] | set[str]) -> bool:
    """Compara sem diferenciar maiúsculas. Login vazio nunca é autorizado."""
    if not isinstance(login, str) or not login.strip():
        return False
    return login.strip().lower() in autorizados


def carregar_do_infra(
    cliente: ClienteHttp,
    leitor: Callable[..., str] = ler_arquivo,
    ref: str = REF_PADRAO,
) -> tuple[dict[str, Any], frozenset[str]]:
    """Lê e valida os dois arquivos do DSP no ``rer-infra``."""
    mapeamento = carregar_mapeamento(
        leitor(cliente, REPOSITORIO_INFRA, CAMINHO_MAPEAMENTO_DSP, ref)
    )
    autorizados = carregar_autorizados(
        leitor(cliente, REPOSITORIO_INFRA, CAMINHO_AUTORIZADOS_DSP, ref)
    )
    return mapeamento, autorizados
