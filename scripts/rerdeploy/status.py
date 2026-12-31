"""Vocabulário de status, agregação das etapas e Relatorio_Execucao do fluxo de deploy.

Funções puras, sem rede e sem acesso ao disco. O mesmo código atende RER e DSP: o
resultado de ``agregar`` depende só do vetor de etapas, nunca do produto.

Regras (requisitos 11.1 a 11.7):
- todo status pertence a ``{SUCESSO, FALHA, NAO_VERIFICADO}``;
- depois da primeira ``FALHA``, as etapas seguintes saem ``NAO_VERIFICADO`` (11.3);
- etapa sem fonte nunca é ``SUCESSO`` (11.6);
- o veredito é ``SUCESSO`` se e somente se todas as etapas são ``SUCESSO``.

O relatório só carrega identificadores e links. Todo texto passa por ``sanitizar``
antes de ser serializado (17.3).
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Iterable, Mapping, Sequence

from rerdeploy.sanitizar import SUFIXOS_HOST_PADRAO, sanitizar

SUCESSO = "SUCESSO"
FALHA = "FALHA"
NAO_VERIFICADO = "NAO_VERIFICADO"
STATUS_VALIDOS = (SUCESSO, FALHA, NAO_VERIFICADO)

VERSAO_ESQUEMA = 1
ETAPAS_KIRO = ("SYNC", "VERIFICACAO")
PRODUTOS = ("rer", "dsp")

MOTIVO_ETAPA_ANTERIOR = "etapa anterior com falha"
MOTIVO_SEM_FONTE = "sem fonte verificável"
MOTIVO_KIRO_AUSENTE = "Agente_Kiro não executou; verificação pendente até a próxima execução"
RISCO_MERGE_WORKFLOW = (
    "Merge por regra de workflow sem revisão humana do código do workflow: "
    "risco aceito e registrado."
)

_AMBIENTE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


@dataclass(frozen=True)
class Etapa:
    """Uma etapa do fluxo (PR, MERGE, BUILD, MANIFESTO, SYNC, VERIFICACAO).

    ``fonte`` é de onde veio a evidência (run, PR, comando). Vazia significa que nada
    comprova o status. ``agente`` vazio é deduzido do nome da etapa.
    """

    nome: str
    status: str
    fonte: str = ""
    detalhe: str = ""
    link: str = ""
    agente: str = ""
    ids: Mapping[str, Any] | None = None

    def __post_init__(self) -> None:
        if self.status not in STATUS_VALIDOS:
            raise ValueError(f"status inválido: {self.status!r}")


def agregar(etapas: Iterable[Etapa]) -> list[Etapa]:
    """Aplica as regras 11.3 e 11.6 e devolve uma lista nova, na mesma ordem."""
    saida: list[Etapa] = []
    falhou = False
    for etapa in etapas:
        if falhou:
            etapa = replace(etapa, status=NAO_VERIFICADO, detalhe=MOTIVO_ETAPA_ANTERIOR)
        elif etapa.status == SUCESSO and not etapa.fonte.strip():
            etapa = replace(etapa, status=NAO_VERIFICADO, detalhe=MOTIVO_SEM_FONTE)
        elif etapa.status == FALHA:
            falhou = True
        saida.append(etapa)
    return saida


def veredito(etapas: Sequence[Etapa]) -> str:
    """``FALHA`` se alguma falha; ``SUCESSO`` só se todas são ``SUCESSO``; senão ``NAO_VERIFICADO``."""
    if any(e.status == FALHA for e in etapas):
        return FALHA
    if etapas and all(e.status == SUCESSO for e in etapas):
        return SUCESSO
    return NAO_VERIFICADO


def marcar_pendentes_kiro(etapas: Iterable[Etapa], kiro_executou: bool) -> list[Etapa]:
    """Requisito 19.7: sem execução do Kiro, sync e verificação ficam ``NAO_VERIFICADO``."""
    saida = []
    for etapa in etapas:
        if not kiro_executou and etapa.nome in ETAPAS_KIRO and etapa.status != FALHA:
            etapa = replace(etapa, status=NAO_VERIFICADO, detalhe=MOTIVO_KIRO_AUSENTE)
        saida.append(etapa)
    return saida


def _agente(etapa: Etapa) -> str:
    if etapa.agente:
        return etapa.agente
    return "kiro" if etapa.nome in ETAPAS_KIRO else "github"


def _etapa_para_dict(etapa: Etapa) -> dict[str, Any]:
    saida: dict[str, Any] = {
        "nome": etapa.nome,
        "status": etapa.status,
        "agente": _agente(etapa),
        "fonte": etapa.fonte,
        "ids": dict(etapa.ids or {}),
        "evidencias": [etapa.link] if etapa.link else [],
    }
    if etapa.detalhe:
        saida["motivo"] = etapa.detalhe
    return saida


def _sem_vazios(valores: Mapping[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in valores.items() if v is not None and v != ""}


def montar_relatorio(
    *,
    produto: str,
    ambiente: str,
    inicio: datetime,
    fim: datetime,
    etapas: Iterable[Etapa],
    repositorios: Sequence[Mapping[str, str]] = (),
    pr_promocao: int | None = None,
    pr_infra: int | None = None,
    run_id: int | None = None,
    sha_merge: str = "",
    links: Iterable[str] = (),
    divergencias_abertas: Iterable[str] = (),
    pre_condicoes: Sequence[Mapping[str, Any]] = (),
    risco_merge_workflow: bool = False,
    pendencias: Iterable[str] = (),
    kiro_executou: bool = True,
    execucao_id: str = "",
) -> dict[str, Any]:
    """Monta o Relatorio_Execucao (dict pronto para ``serializar``).

    Aplica ``marcar_pendentes_kiro`` e ``agregar`` e calcula ``status_final``.
    ``sha_merge`` é o SHA do commit de merge (6.6). ``divergencias_abertas`` lista o que
    afeta o ambiente (16.6). ``risco_merge_workflow`` registra o risco aceito do merge
    por regra de workflow (22.8).
    """
    if produto not in PRODUTOS:
        raise ValueError(f"produto inválido: {produto!r}")
    if not _AMBIENTE.match(ambiente):
        raise ValueError(f"ambiente inválido: {ambiente!r}")
    final = agregar(marcar_pendentes_kiro(etapas, kiro_executou))
    todos_links: list[str] = []
    for link in [*links, *(e.link for e in final)]:
        if link and link not in todos_links:
            todos_links.append(link)
    return {
        "versao_esquema": VERSAO_ESQUEMA,
        "execucao_id": execucao_id or f"{inicio:%Y-%m-%dT%H%M}-{produto}-{ambiente}-001",
        "produto": produto,
        "ambiente": ambiente,
        "inicio": inicio.isoformat(),
        "fim": fim.isoformat(),
        "repositorios": [dict(r) for r in repositorios],
        "identificadores": _sem_vazios(
            {
                "pr_promocao": pr_promocao,
                "pr_infra": pr_infra,
                "run_id": run_id,
                "sha_merge": sha_merge,
            }
        ),
        "links": todos_links,
        "etapas": [_etapa_para_dict(e) for e in final],
        "pre_condicoes": [dict(p) for p in pre_condicoes],
        "divergencias_abertas": list(divergencias_abertas),
        "riscos_aceitos": [RISCO_MERGE_WORKFLOW] if risco_merge_workflow else [],
        "status_final": veredito(final),
        "pendencias": list(pendencias),
    }


def _sanitizar_valor(valor: Any, sufixos: Sequence[str]) -> Any:
    if isinstance(valor, str):
        return sanitizar(valor, sufixos)
    if isinstance(valor, Mapping):
        return {
            sanitizar(str(k), sufixos): _sanitizar_valor(v, sufixos) for k, v in valor.items()
        }
    if isinstance(valor, (list, tuple)):
        return [_sanitizar_valor(v, sufixos) for v in valor]
    return valor


def serializar(
    relatorio: Mapping[str, Any], sufixos_host: Iterable[str] = SUFIXOS_HOST_PADRAO
) -> str:
    """JSON determinístico (chaves ordenadas, UTF-8, termina em quebra de linha).

    Todo texto passa por ``sanitizar`` antes de ser gravado (17.3).
    """
    sufixos = tuple(sufixos_host)
    limpo = _sanitizar_valor(relatorio, sufixos)
    return json.dumps(limpo, ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def nome_arquivo(relatorio: Mapping[str, Any]) -> str:
    """Nome com data, hora, produto e ambiente (17.2). Ex.: ``relatorio-2026-12-22_153000-dsp-dev.json``."""
    inicio = datetime.fromisoformat(relatorio["inicio"])
    produto, ambiente = relatorio["produto"], relatorio["ambiente"]
    if produto not in PRODUTOS or not _AMBIENTE.match(ambiente):
        raise ValueError("produto ou ambiente inválido para nome de arquivo")
    return f"relatorio-{inicio:%Y-%m-%d_%H%M%S}-{produto}-{ambiente}.json"
