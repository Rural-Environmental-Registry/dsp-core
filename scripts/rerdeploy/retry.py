"""Política de nova tentativa do build e chamadas à API com recuo.

- Build: 1 nova execução por commit, só para falha transitória indicada pelo log.
- API: até 3 novas tentativas, com espera de 5, 15 e 45 segundos antes de cada uma,
  para 5xx e limite de taxa (429, ou 403 com ``X-RateLimit-Remaining: 0``).
  Outros 4xx não se repetem.

O ``sleep`` é injetável para teste.
"""

from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from typing import Callable, Iterable, Mapping

RECUOS_SEGUNDOS = (5, 15, 45)
MAX_NOVAS_EXECUCOES_BUILD = 1

# Padrões do log (sem diferenciar maiúsculas): rede, timeout e checkout de repositório irmão.
PADROES_TRANSITORIOS = (
    r"connection (?:reset|refused|timed out|closed)",
    r"timed? ?out",
    r"i/o timeout",
    r"temporary failure in name resolution",
    r"could not resolve host",
    r"network is unreachable",
    r"tls handshake timeout",
    r"unexpected eof",
    r"early eof",
    r"rpc failed",
    r"remote end hung up unexpectedly",
    r"fatal: unable to access",
    r"\b50[234]\b.*(?:bad gateway|service unavailable|gateway time-?out)",
    r"failed to (?:fetch|checkout)",
    r"the process '/usr/bin/git' failed with exit code 128",
)


def falha_transitoria(log: str, padroes: Iterable[str] = PADROES_TRANSITORIOS) -> bool:
    """Indica se o log casa com algum padrão de falha transitória."""
    return any(re.search(p, log, re.IGNORECASE) for p in padroes)


def deve_repetir_build(
    log: str,
    novas_execucoes_feitas: int,
    padroes: Iterable[str] = PADROES_TRANSITORIOS,
) -> bool:
    """Autoriza 1 nova execução por commit, só se a falha for transitória.

    ``novas_execucoes_feitas``: quantas novas execuções já ocorreram para o commit.
    """
    if novas_execucoes_feitas >= MAX_NOVAS_EXECUCOES_BUILD:
        return False
    return falha_transitoria(log, padroes)


@dataclass(frozen=True)
class RespostaHttp:
    status: int
    headers: Mapping[str, str] = field(default_factory=dict)
    corpo: object = None


def resposta_repetivel(resposta: RespostaHttp) -> bool:
    """5xx, 429 e 403 com ``X-RateLimit-Remaining: 0`` são repetíveis; outros 4xx não."""
    if resposta.status >= 500:
        return True
    if resposta.status == 429:
        return True
    if resposta.status == 403:
        cabecalhos = {k.lower(): str(v).strip() for k, v in resposta.headers.items()}
        return cabecalhos.get("x-ratelimit-remaining") == "0"
    return False


def chamar_com_retry(
    chamada: Callable[[], RespostaHttp],
    sleep: Callable[[float], None] = time.sleep,
    recuos: Iterable[float] = RECUOS_SEGUNDOS,
) -> RespostaHttp:
    """Executa ``chamada`` e repete conforme ``recuos`` enquanto a resposta for repetível.

    Devolve a última resposta (sucesso, 4xx não repetível ou falha após esgotar os recuos).
    """
    resposta = chamada()
    for espera in recuos:
        if not resposta_repetivel(resposta):
            return resposta
        sleep(espera)
        resposta = chamada()
    return resposta