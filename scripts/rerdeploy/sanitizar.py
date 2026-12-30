"""Mascaramento de segredos e dados internos em texto de relatório, comentário ou issue.

Função pura e idempotente. Cobre chave privada (bloco PEM), tokens do GitHub
(``ghp_``, ``gho_``, ``ghs_``, ``ghu_``, ``ghr_``, ``github_pat_``), JWT, cabeçalho
``Bearer``, IPs da rede ``10.x.x.x`` e nomes de host internos.

Os sufixos de host interno são um parâmetro: o padrão cobre apenas sufixos genéricos
(``.internal``, ``.local``, ``.lan``, ``.svc``, ``.cluster.local``). O orquestrador deve
passar os sufixos do próprio ambiente; este módulo não conhece domínios reais.
"""

from __future__ import annotations

import re
from typing import Iterable

SUFIXOS_HOST_PADRAO = ("internal", "local", "lan", "svc", "cluster.local")

MASCARA_CHAVE = "[REDIGIDO:chave-privada]"
MASCARA_TOKEN = "[REDIGIDO:token]"
MASCARA_IP = "[REDIGIDO:ip]"
MASCARA_HOST = "[REDIGIDO:host]"

_PEM = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"
    r"(?:.*?-----END [A-Z0-9 ]*PRIVATE KEY-----|.*\Z)",
    re.DOTALL,
)
_TOKENS = (
    re.compile(r"github_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"eyJ[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]*"),
)
_BEARER = re.compile(r"(Bearer\s+)[A-Za-z0-9._~+/=-]{8,}", re.IGNORECASE)
_OCTETO = r"(?:25[0-5]|2[0-4]\d|1\d\d|[1-9]?\d)"
_IP10 = re.compile(rf"(?<![\w.])10(?:\.{_OCTETO}){{3}}(?![\w]|\.\d)")


def _regex_host(sufixos: Iterable[str]) -> re.Pattern[str] | None:
    limpos = sorted(
        {s.strip().lstrip(".").lower() for s in sufixos if s and s.strip().strip(".")},
        key=len,
        reverse=True,
    )
    if not limpos:
        return None
    alternativa = "|".join(re.escape(s) for s in limpos)
    return re.compile(
        rf"(?<![\w.-])(?:[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?\.)+(?:{alternativa})(?![\w-])",
        re.IGNORECASE,
    )


def sanitizar(texto: str, sufixos_host: Iterable[str] = SUFIXOS_HOST_PADRAO) -> str:
    """Devolve ``texto`` sem chave privada, token, IP ``10.x.x.x`` e host interno.

    ``sufixos_host``: sufixos de DNS considerados internos (sem ponto inicial).
    """
    saida = _PEM.sub(MASCARA_CHAVE, texto)
    for padrao in _TOKENS:
        saida = padrao.sub(MASCARA_TOKEN, saida)
    saida = _BEARER.sub(lambda m: m.group(1) + MASCARA_TOKEN, saida)
    saida = _IP10.sub(MASCARA_IP, saida)
    host = _regex_host(sufixos_host)
    if host is not None:
        saida = host.sub(MASCARA_HOST, saida)
    return saida