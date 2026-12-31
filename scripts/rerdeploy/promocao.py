"""Verificacao_Promocao: avalia o PR_Promocao de ``develop`` para ``release/<ambiente>``.

Estrutura (decisões 20, 22, 25, 26, 30 e 31 da spec agentic-git-deploy-automation):

- ``avaliar`` e ``resumo`` são puras. A decisão nunca depende de IA.
- ``coletar_*`` leem a API do GitHub por um cliente injetável que só tem ``get`` e
  passam por ``retry.chamar_com_retry``.
- ``aprovar_pr``, ``mesclar_pr``, ``descartar_reviews_app`` e ``publicar_comentario``
  escrevem na API por um cliente de escrita separado.
- A CLI (``python -m rerdeploy.promocao``) é usada pelo workflow ``verificacao-promocao.yml``.

Segurança: todo dado do evento e da API é tratado como dado. O módulo nunca faz
checkout nem executa código do PR, e os tokens ficam só em cabeçalho HTTP.

Códigos de saída da CLI: 0 sucesso; 1 ação recusada pela guarda (decisão não permite);
2 configuração ou entrada inválida; 3 falha na API.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Callable, Mapping, Protocol, Sequence

import yaml
from jsonschema import Draft202012Validator

from . import infra_config, irmaos_dsp
from .irmaos_dsp import ErroApi
from .retry import RespostaHttp, chamar_com_retry
from .sanitizar import SUFIXOS_HOST_PADRAO, sanitizar

MARCADOR = "<!-- verificacao-promocao -->"
REPOSITORIO_DSP_CORE = "Rural-Environmental-Registry/dsp-core"
ORGANIZACAO = irmaos_dsp.ORGANIZACAO
BRANCH_ORIGEM = irmaos_dsp.BRANCH_ORIGEM
CAMINHO_WORKFLOWS = ".github/workflows/"
AUTOR_COMENTARIO_PADRAO = "github-actions[bot]"
ESPERA_CHECKS_MIN_PADRAO = 30
INTERVALO_CHECKS_S = 30
LIMITE_COMMITS_API = 250
LIMITE_COMENTARIO = 60000
API = "https://api.github.com"

PASSA = "passa"
FALHA = "falha"
NAO_SE_APLICA = "nao_se_aplica"
_ROTULO_ESTADO = {PASSA: "passa", FALHA: "FALHA", NAO_SE_APLICA: "não se aplica"}

RAIZ = Path(__file__).resolve().parents[2]
CAMINHO_MANIFESTO = RAIZ / "config" / "manifesto.yaml"
CAMINHO_SCHEMA_MANIFESTO = RAIZ / "schema" / "manifesto.schema.json"


# ---------------------------------------------------------------------------
# Modelo de entrada
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PrAssociado:
    """PR ao qual um commit está associado (``/commits/{sha}/pulls``)."""

    numero: int
    autor: str
    base: str
    mesclado: bool
    aprovadores: tuple[str, ...] = ()


@dataclass(frozen=True)
class Commit:
    sha: str
    merge: bool
    prs: tuple[PrAssociado, ...] = ()


@dataclass(frozen=True)
class Check:
    nome: str
    status: str  # "completed" quando concluído
    conclusao: str | None = None


@dataclass(frozen=True)
class CommitAusente:
    """Commit de ``release/<ambiente>`` que não está em ``develop``."""

    sha: str
    merge: bool


@dataclass(frozen=True)
class ReviewApp:
    id: int
    commit_id: str


@dataclass(frozen=True)
class Irmaos:
    """Resultado do Check_Irmaos_DSP (``rerdeploy.irmaos_dsp``)."""

    aprovado: bool
    pendentes: tuple[tuple[str, str], ...] = ()  # (repositório, motivo)
    motivo: str = ""


@dataclass(frozen=True)
class EntradaPromocao:
    repositorio: str  # owner/repo do chamador
    ambiente: str
    numero: int
    autor: str
    base: str
    head_ref: str
    base_repositorio: str
    head_repositorio: str
    head_sha: str
    mergeable: bool | None
    commits: tuple[Commit, ...]
    arquivos: tuple[str, ...]
    checks: tuple[Check, ...]
    commits_ausentes_em_develop: tuple[CommitAusente, ...]
    version_base: str | None
    version_head: str | None
    autorizados: frozenset[str]
    manifesto: Mapping[str, Any]
    login_app: str
    commits_truncados: bool = False
    autorizados_disponiveis: bool = True
    irmaos: Irmaos | None = None
    agente_bloqueou: bool = False
    prs_duplicados: tuple[int, ...] = ()
    reviews_app: tuple[ReviewApp, ...] = ()

    @property
    def produto(self) -> str:
        return self.repositorio.rsplit("/", 1)[-1]

    @property
    def base_esperada(self) -> str:
        return f"release/{self.ambiente}"


@dataclass(frozen=True)
class ResultadoRegra:
    id: str
    titulo: str
    estado: str
    motivo: str


@dataclass(frozen=True)
class Resultado:
    aprovar: bool
    regras: tuple[ResultadoRegra, ...]

    def regra(self, id_regra: str) -> ResultadoRegra:
        return next(r for r in self.regras if r.id == id_regra)

    @property
    def falhas(self) -> tuple[ResultadoRegra, ...]:
        return tuple(r for r in self.regras if r.estado == FALHA)


# ---------------------------------------------------------------------------
# Avaliação (pura)
# ---------------------------------------------------------------------------


def _curto(sha: str) -> str:
    return sha[:7]


def _mesmo_login(a: str, b: str) -> bool:
    def norm(x: str) -> str:
        x = x.strip().lower()
        return x[: -len("[bot]")] if x.endswith("[bot]") else x

    return bool(a.strip()) and bool(b.strip()) and norm(a) == norm(b)


def _resumir(itens: Sequence[str], limite: int = 10) -> str:
    itens = list(itens)
    if len(itens) <= limite:
        return ", ".join(itens)
    return ", ".join(itens[:limite]) + f" e mais {len(itens) - limite}"


def _head_em_develop(e: EntradaPromocao) -> bool:
    return e.head_ref == BRANCH_ORIGEM and e.head_repositorio == e.base_repositorio


def _pr_aceito(p: PrAssociado, e: EntradaPromocao) -> bool:
    if infra_config.autor_autorizado(p.autor, e.autorizados):
        return True
    return any(
        not _mesmo_login(a, p.autor) and not _mesmo_login(a, e.login_app) for a in p.aprovadores
    )


def _r1(e: EntradaPromocao) -> ResultadoRegra:
    titulo = "Commits vêm de PR mesclado em develop"
    if e.commits_truncados:
        return ResultadoRegra("R1", titulo, FALHA, f"PR com {LIMITE_COMMITS_API} commits ou mais: lista truncada pela API.")
    if not e.commits:
        return ResultadoRegra("R1", titulo, FALHA, "Nada a promover: o PR não tem commits.")
    problemas: list[str] = []
    for c in e.commits:
        if c.merge:
            continue
        if not _head_em_develop(e):
            problemas.append(f"{_curto(c.sha)} (head fora de {BRANCH_ORIGEM})")
            continue
        prs = [p for p in c.prs if p.base == BRANCH_ORIGEM and p.mesclado]
        if not prs:
            problemas.append(f"{_curto(c.sha)} (sem PR mesclado em {BRANCH_ORIGEM})")
        elif not any(_pr_aceito(p, e) for p in prs):
            numeros = ", ".join(f"#{p.numero}" for p in prs)
            problemas.append(f"{_curto(c.sha)} (PR {numeros} de autor fora do time, sem review de outra pessoa)")
    if problemas:
        return ResultadoRegra("R1", titulo, FALHA, _resumir(problemas))
    return ResultadoRegra("R1", titulo, PASSA, "Todos os commits vêm de PR mesclado em develop.")


def _r2(e: EntradaPromocao) -> ResultadoRegra:
    titulo = "Checks da head concluídos com sucesso"
    pendentes = [c.nome for c in e.checks if c.status != "completed"]
    falhas = [c.nome for c in e.checks if c.status == "completed" and c.conclusao not in irmaos_dsp.CONCLUSOES_VERDES]
    if falhas or pendentes:
        partes = []
        if falhas:
            partes.append("com falha: " + _resumir(falhas))
        if pendentes:
            partes.append("pendente: " + _resumir(pendentes))
        return ResultadoRegra("R2", titulo, FALHA, "; ".join(partes))
    if not e.checks:
        return ResultadoRegra("R2", titulo, PASSA, "Nenhum check na head (conta como verde).")
    return ResultadoRegra("R2", titulo, PASSA, f"{len(e.checks)} check(s) verde(s).")


def _r3(e: EntradaPromocao) -> ResultadoRegra:
    titulo = "Sem conflito e sem commit próprio em release"
    motivos: list[str] = []
    if e.mergeable is None:
        motivos.append("mergeabilidade indeterminada")
    elif not e.mergeable:
        motivos.append("PR com conflito")
    fora = [c.sha for c in e.commits_ausentes_em_develop if not c.merge]
    if fora:
        motivos.append(f"commits de {e.base_esperada} ausentes em {BRANCH_ORIGEM} que não são merge: " + _resumir([_curto(s) for s in fora]))
    if motivos:
        return ResultadoRegra("R3", titulo, FALHA, "; ".join(motivos))
    return ResultadoRegra("R3", titulo, PASSA, "Sem conflito; commits só de merge em release.")


def _r4(e: EntradaPromocao) -> ResultadoRegra:
    titulo = "VERSION foi alterado"
    if e.version_base is None and e.version_head is None:
        return ResultadoRegra("R4", titulo, NAO_SE_APLICA, "Não há arquivo VERSION na base nem na head.")
    if e.version_base is None or e.version_head is None:
        onde = "na base" if e.version_base is None else "na head"
        return ResultadoRegra("R4", titulo, FALHA, f"O arquivo VERSION existe só em um dos lados (ausente {onde}).")
    if e.version_base.strip() == e.version_head.strip():
        return ResultadoRegra("R4", titulo, FALHA, f"VERSION não mudou ({e.version_head.strip()}).")
    return ResultadoRegra("R4", titulo, PASSA, f"VERSION mudou de {e.version_base.strip()} para {e.version_head.strip()}.")


def _r5(e: EntradaPromocao) -> ResultadoRegra:
    titulo = "Nenhum arquivo em .github/workflows alterado"
    tocados = [a for a in e.arquivos if a.startswith(CAMINHO_WORKFLOWS)]
    if tocados:
        return ResultadoRegra("R5", titulo, FALHA, "Alterados: " + _resumir(tocados))
    return ResultadoRegra("R5", titulo, PASSA, "Nenhum arquivo de workflow alterado.")


def _r6(e: EntradaPromocao) -> ResultadoRegra:
    titulo = "Irmãos do DSP prontos (Check_Irmaos_DSP)"
    if e.repositorio != REPOSITORIO_DSP_CORE:
        return ResultadoRegra("R6", titulo, NAO_SE_APLICA, f"Só se aplica ao {REPOSITORIO_DSP_CORE}.")
    if e.irmaos is None:
        return ResultadoRegra("R6", titulo, FALHA, "Check_Irmaos_DSP não foi executado.")
    if e.irmaos.aprovado:
        return ResultadoRegra("R6", titulo, PASSA, "Todos os irmãos estão prontos.")
    detalhe = e.irmaos.motivo or "; ".join(f"{r}: {m}" for r, m in e.irmaos.pendentes)
    return ResultadoRegra("R6", titulo, FALHA, detalhe or "Há irmãos pendentes.")


def _r7(e: EntradaPromocao) -> ResultadoRegra:
    titulo = "Autor pertence ao Time_Autorizado_DTP"
    if not e.autorizados_disponiveis:
        return ResultadoRegra("R7", titulo, FALHA, "Lista de autorizados indisponível; sem aprovação automática.")
    if infra_config.autor_autorizado(e.autor, e.autorizados):
        return ResultadoRegra("R7", titulo, PASSA, "Autor do time autorizado.")
    return ResultadoRegra("R7", titulo, FALHA, "Autor fora do time autorizado; precisa de aprovação humana.")


def _r8(e: EntradaPromocao) -> ResultadoRegra:
    titulo = "Agente_GitHub não bloqueou"
    if e.agente_bloqueou:
        return ResultadoRegra("R8", titulo, FALHA, "O Agente_GitHub bloqueou a promoção.")
    return ResultadoRegra("R8", titulo, PASSA, "Sem bloqueio do Agente_GitHub.")


def _r9(e: EntradaPromocao) -> ResultadoRegra:
    titulo = "Ambiente permite aprovação automática"
    cfg = (e.manifesto.get("ambientes") or {}).get(e.ambiente)
    if not isinstance(cfg, Mapping):
        return ResultadoRegra("R9", titulo, FALHA, f"Ambiente {e.ambiente} não está no Manifesto.")
    if cfg.get("habilitado") is not True:
        return ResultadoRegra("R9", titulo, FALHA, f"Ambiente {e.ambiente} não está habilitado.")
    if cfg.get("aprovacao_automatica") is not True:
        return ResultadoRegra("R9", titulo, FALHA, f"Aprovação automática desligada em {e.ambiente}.")
    return ResultadoRegra("R9", titulo, PASSA, f"Aprovação automática liberada em {e.ambiente}.")


def _escopo(e: EntradaPromocao) -> ResultadoRegra:
    titulo = "PR de develop para a branch do ambiente (28.14)"
    motivos = []
    if e.base != e.base_esperada:
        motivos.append(f"base é {e.base}, esperado {e.base_esperada}")
    if e.head_ref != BRANCH_ORIGEM:
        motivos.append(f"head é {e.head_ref}, esperado {BRANCH_ORIGEM}")
    if e.head_repositorio != e.base_repositorio:
        motivos.append("head vem de outro repositório")
    if motivos:
        return ResultadoRegra("ESCOPO", titulo, FALHA, "; ".join(motivos))
    return ResultadoRegra("ESCOPO", titulo, PASSA, f"{BRANCH_ORIGEM} para {e.base_esperada}.")


def _autoria_app(e: EntradaPromocao) -> ResultadoRegra:
    titulo = "PR não é de autoria do App (13.6, 22.3)"
    if _mesmo_login(e.autor, e.login_app):
        return ResultadoRegra("AUTORIA_APP", titulo, FALHA, "O App não aprova PR de própria autoria.")
    return ResultadoRegra("AUTORIA_APP", titulo, PASSA, "Autor diferente do App.")


def avaliar(entrada: EntradaPromocao) -> Resultado:
    """Aplica R1 a R9 mais o escopo e a autoria. ``aprovar`` só vale sem nenhuma falha."""
    regras = (
        _escopo(entrada),
        _autoria_app(entrada),
        _r1(entrada),
        _r2(entrada),
        _r3(entrada),
        _r4(entrada),
        _r5(entrada),
        _r6(entrada),
        _r7(entrada),
        _r8(entrada),
        _r9(entrada),
    )
    return Resultado(aprovar=all(r.estado != FALHA for r in regras), regras=regras)


# ---------------------------------------------------------------------------
# Resumo (comentário único)
# ---------------------------------------------------------------------------


def _celula(texto: str) -> str:
    return " ".join(str(texto).split()).replace("|", "\\|")


def _neutralizar(texto: str) -> str:
    """Uma linha, sem menção ativa (``@``) em texto vindo de terceiros."""
    return " ".join(str(texto).split()).replace("@", "@\u200b")


def _montar_resumo(e: EntradaPromocao, r: Resultado, max_itens: int | None) -> str:
    L: list[str] = [MARCADOR, "## Verificação da promoção", ""]
    L.append(
        f"**Produto:** {e.produto} · **Ambiente:** {e.ambiente} · "
        f"**PR:** #{e.numero} (`{e.head_ref}` para `{e.base}`) · **Autor:** {_neutralizar(e.autor)}"
    )
    L.append("")
    if r.aprovar:
        L.append("**Decisão:** aprovação automática liberada. O App aprova e mescla o PR.")
    else:
        L.append("**Decisão:** sem aprovação automática. O PR segue para aprovação humana.")
    if not e.commits:
        L += ["", "> Nada a promover: o PR não tem commits novos."]
    if e.prs_duplicados:
        L += ["", "> PR duplicado já aberto: " + ", ".join(f"#{n}" for n in e.prs_duplicados) + "."]
    L += ["", "### Regras", "", "| Regra | Estado | Motivo |", "|---|---|---|"]
    for x in r.regras:
        L.append(f"| {x.id}: {_celula(x.titulo)} | {_ROTULO_ESTADO[x.estado]} | {_celula(_neutralizar(x.motivo))} |")

    L += ["", "### VERSION", ""]
    if e.version_base is None and e.version_head is None:
        L.append("Não se aplica: não há arquivo VERSION na base nem na head.")
    else:
        anterior = e.version_base.strip() if e.version_base is not None else "(ausente)"
        novo = e.version_head.strip() if e.version_head is not None else "(ausente)"
        L.append(f"Anterior: `{anterior}` · Novo: `{novo}`")

    def lista(titulo: str, itens: list[str]) -> None:
        L.extend(["", f"### {titulo} ({len(itens)})", ""])
        mostrados = itens if max_itens is None else itens[:max_itens]
        L.extend(mostrados)
        if len(mostrados) < len(itens):
            L.append(f"- … e mais {len(itens) - len(mostrados)}")
        if not itens:
            L.append("Nenhum.")

    lista("Commits", [f"- `{_curto(c.sha)}`" + (" (merge)" if c.merge else "") for c in e.commits])
    lista("Arquivos alterados", [f"- `{a}`" for a in e.arquivos])

    if e.repositorio == REPOSITORIO_DSP_CORE:
        L += ["", "### Irmãos do DSP", ""]
        if e.irmaos is None:
            L.append("Check_Irmaos_DSP não foi executado.")
        elif e.irmaos.aprovado:
            L.append("Todos os irmãos estão prontos.")
        else:
            for repo, motivo in e.irmaos.pendentes:
                L.append(f"- **{repo}**: {_neutralizar(motivo)}")
            if not e.irmaos.pendentes:
                L.append(_neutralizar(e.irmaos.motivo) or "Há irmãos pendentes.")
    return "\n".join(L) + "\n"


def resumo(
    entrada: EntradaPromocao,
    resultado: Resultado,
    sufixos_host: Sequence[str] = SUFIXOS_HOST_PADRAO,
) -> str:
    """Comentário único, determinístico, com marcador na primeira linha e já sanitizado.

    As listas de commits e de arquivos saem completas. Só passam a ser cortadas se o
    texto ultrapassar o limite de comentário do GitHub.
    """
    texto = _montar_resumo(entrada, resultado, None)
    for limite in (200, 50, 10):
        if len(texto) <= LIMITE_COMENTARIO:
            break
        texto = _montar_resumo(entrada, resultado, limite)
    return sanitizar(texto, sufixos_host)


# ---------------------------------------------------------------------------
# Cliente HTTP e coleta (só GET)
# ---------------------------------------------------------------------------


class Leitura(Protocol):
    def get(self, caminho: str, aceitar: str | None = None) -> RespostaHttp: ...


class Escrita(Protocol):
    def enviar(self, metodo: str, caminho: str, corpo: Mapping[str, Any] | None = None) -> RespostaHttp: ...


class ClienteGithub:
    """Cliente da API do GitHub (urllib). O token vai só no cabeçalho Authorization."""

    def __init__(self, token: str, timeout: float = 30.0) -> None:
        self._token = token
        self._timeout = timeout

    def _chamar(self, metodo: str, caminho: str, corpo: Mapping[str, Any] | None, aceitar: str | None) -> RespostaHttp:
        if not caminho.startswith("/"):
            raise ErroApi(0, "caminho inválido")
        cabecalhos = {
            "Accept": aceitar or "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "rerdeploy-verificacao-promocao",
        }
        if self._token:
            cabecalhos["Authorization"] = f"Bearer {self._token}"
        dados = None
        if corpo is not None:
            dados = json.dumps(corpo).encode("utf-8")
            cabecalhos["Content-Type"] = "application/json"
        pedido = urllib.request.Request(API + caminho, data=dados, headers=cabecalhos, method=metodo)
        try:
            with urllib.request.urlopen(pedido, timeout=self._timeout) as r:  # noqa: S310
                status, hdrs, bruto = r.status, dict(r.headers), r.read()
        except urllib.error.HTTPError as erro:
            status, hdrs, bruto = erro.code, dict(erro.headers), erro.read()
        except (urllib.error.URLError, TimeoutError, OSError):
            return RespostaHttp(599, {}, None)  # repetível pela política de retry
        texto = bruto.decode("utf-8", errors="replace")
        if aceitar and "json" not in aceitar:
            return RespostaHttp(status, hdrs, texto)
        try:
            return RespostaHttp(status, hdrs, json.loads(texto) if texto else None)
        except ValueError:
            return RespostaHttp(status, hdrs, texto)

    def get(self, caminho: str, aceitar: str | None = None) -> RespostaHttp:
        return self._chamar("GET", caminho, None, aceitar)

    def enviar(self, metodo: str, caminho: str, corpo: Mapping[str, Any] | None = None) -> RespostaHttp:
        return self._chamar(metodo, caminho, corpo, None)


def _sem_query(caminho: str) -> str:
    return caminho.split("?")[0]


def _obter(
    leitura: Leitura,
    caminho: str,
    sleep: Callable[[float], None] = time.sleep,
    aceitar: str | None = None,
    ausente_ok: bool = False,
) -> Any:
    resposta = chamar_com_retry(lambda: leitura.get(caminho, aceitar), sleep=sleep)
    if ausente_ok and resposta.status == 404:
        return None
    if not 200 <= resposta.status < 300:
        raise ErroApi(resposta.status, _sem_query(caminho))
    return resposta.corpo


def _paginar(
    leitura: Leitura,
    caminho: str,
    sleep: Callable[[float], None],
    chave: str | None = None,
    por_pagina: int = 100,
    max_paginas: int = 10,
) -> list[Any]:
    itens: list[Any] = []
    separador = "&" if "?" in caminho else "?"
    for pagina in range(1, max_paginas + 1):
        corpo = _obter(leitura, f"{caminho}{separador}per_page={por_pagina}&page={pagina}", sleep)
        lote = (corpo or {}).get(chave, []) if chave else (corpo or [])
        itens.extend(lote)
        if len(lote) < por_pagina:
            break
    return itens


def _enviar(
    escrita: Escrita,
    metodo: str,
    caminho: str,
    corpo: Mapping[str, Any] | None,
    sleep: Callable[[float], None] = time.sleep,
) -> Any:
    resposta = chamar_com_retry(lambda: escrita.enviar(metodo, caminho, corpo), sleep=sleep)
    if not 200 <= resposta.status < 300:
        raise ErroApi(resposta.status, _sem_query(caminho))
    return resposta.corpo


def _login(usuario: Mapping[str, Any] | None) -> str:
    return str((usuario or {}).get("login") or "")


def coletar_pr(
    leitura: Leitura,
    repositorio: str,
    numero: int,
    sleep: Callable[[float], None] = time.sleep,
    tentativas_mergeable: int = 5,
    espera_mergeable_s: float = 3.0,
) -> dict[str, Any]:
    """Lê o PR. ``mergeable`` pode vir nulo enquanto o GitHub calcula; repete até 5 vezes."""
    pr = _obter(leitura, f"/repos/{repositorio}/pulls/{numero}", sleep)
    for _ in range(tentativas_mergeable):
        if pr.get("mergeable") is not None:
            break
        sleep(espera_mergeable_s)
        pr = _obter(leitura, f"/repos/{repositorio}/pulls/{numero}", sleep)
    return {
        "autor": _login(pr.get("user")),
        "base": str((pr.get("base") or {}).get("ref") or ""),
        "base_repositorio": str(((pr.get("base") or {}).get("repo") or {}).get("full_name") or ""),
        "head_ref": str((pr.get("head") or {}).get("ref") or ""),
        "head_repositorio": str(((pr.get("head") or {}).get("repo") or {}).get("full_name") or ""),
        "head_sha": str((pr.get("head") or {}).get("sha") or ""),
        "mergeable": pr.get("mergeable"),
    }


def _aprovadores(reviews: Sequence[Mapping[str, Any]]) -> tuple[str, ...]:
    """Logins cuja última review decisiva (aprovada, reprovada ou descartada) é APPROVED."""
    ultimo: dict[str, str] = {}
    for rv in reviews:
        estado = rv.get("state")
        if estado in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED"):
            ultimo[_login(rv.get("user")).lower()] = estado
    return tuple(sorted(login for login, estado in ultimo.items() if estado == "APPROVED" and login))


def coletar_commits(
    leitura: Leitura,
    repositorio: str,
    numero: int,
    autorizados: frozenset[str],
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[tuple[Commit, ...], bool]:
    """Commits do PR com o PR associado de cada commit não-merge. Devolve (commits, truncado)."""
    brutos = _paginar(leitura, f"/repos/{repositorio}/pulls/{numero}/commits", sleep, max_paginas=3)
    truncado = len(brutos) >= LIMITE_COMMITS_API
    reviews_por_pr: dict[int, tuple[str, ...]] = {}
    commits: list[Commit] = []
    for bruto in brutos:
        sha = str(bruto["sha"])
        merge = len(bruto.get("parents") or []) > 1
        prs: list[PrAssociado] = []
        if not merge:
            for p in _obter(leitura, f"/repos/{repositorio}/commits/{sha}/pulls", sleep) or []:
                base = str((p.get("base") or {}).get("ref") or "")
                mesclado = bool(p.get("merged_at"))
                autor = _login(p.get("user"))
                aprovadores: tuple[str, ...] = ()
                if base == BRANCH_ORIGEM and mesclado and not infra_config.autor_autorizado(autor, autorizados):
                    n = int(p["number"])
                    if n not in reviews_por_pr:
                        revs = _paginar(leitura, f"/repos/{repositorio}/pulls/{n}/reviews", sleep)
                        reviews_por_pr[n] = _aprovadores(revs)
                    aprovadores = reviews_por_pr[n]
                prs.append(PrAssociado(int(p["number"]), autor, base, mesclado, aprovadores))
        commits.append(Commit(sha, merge, tuple(prs)))
    return tuple(commits), truncado


def coletar_arquivos(
    leitura: Leitura, repositorio: str, numero: int, sleep: Callable[[float], None] = time.sleep
) -> tuple[str, ...]:
    """Arquivos do PR, incluindo o nome anterior de arquivos renomeados."""
    nomes: list[str] = []
    for f in _paginar(leitura, f"/repos/{repositorio}/pulls/{numero}/files", sleep, max_paginas=30):
        nomes.append(str(f["filename"]))
        if f.get("previous_filename"):
            nomes.append(str(f["previous_filename"]))
    return tuple(sorted(set(nomes)))


def _run_id_do_check(run: Mapping[str, Any]) -> str | None:
    url = str(run.get("details_url") or "")
    marca = "/actions/runs/"
    if marca not in url:
        return None
    return url.split(marca, 1)[1].split("/", 1)[0] or None


def coletar_checks(
    leitura: Leitura,
    repositorio: str,
    sha: str,
    run_id_proprio: str | None = None,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[Check, ...]:
    """Check runs e statuses do SHA, sem os da própria execução (``run_id_proprio``)."""
    checks: list[Check] = []
    for run in _paginar(leitura, f"/repos/{repositorio}/commits/{sha}/check-runs", sleep, chave="check_runs"):
        if run_id_proprio and _run_id_do_check(run) == str(run_id_proprio):
            continue
        checks.append(Check(str(run.get("name") or "sem nome"), str(run.get("status") or ""), run.get("conclusion")))
    for item in _paginar(leitura, f"/repos/{repositorio}/commits/{sha}/status", sleep, chave="statuses"):
        # Reaproveita a tradução da API de status legada do Check_Irmaos_DSP.
        situacao, conclusao = irmaos_dsp._situacao_status_legado(str(item.get("state") or ""))
        checks.append(Check(str(item.get("context") or "sem nome"), situacao, conclusao))
    return tuple(checks)


def aguardar_checks(
    obter: Callable[[], tuple[Check, ...]],
    espera_min: float,
    sleep: Callable[[float], None] = time.sleep,
    intervalo_s: float = INTERVALO_CHECKS_S,
) -> tuple[Check, ...]:
    """Repete ``obter`` enquanto houver check pendente, por até ``espera_min`` minutos.

    O tempo é contado pela soma das esperas, o que mantém o teste determinístico.
    """
    limite = max(0.0, espera_min) * 60
    esperado = 0.0
    checks = obter()
    while any(c.status != "completed" for c in checks) and esperado < limite:
        sleep(intervalo_s)
        esperado += intervalo_s
        checks = obter()
    return checks


def coletar_ausentes_em_develop(
    leitura: Leitura, repositorio: str, base: str, sleep: Callable[[float], None] = time.sleep
) -> tuple[CommitAusente, ...]:
    """Commits da branch do ambiente que ``develop`` não tem (``compare develop...base``)."""
    cmp = _obter(leitura, f"/repos/{repositorio}/compare/{BRANCH_ORIGEM}...{urllib.parse.quote(base, safe='/')}", sleep)
    commits = [
        CommitAusente(str(c["sha"]), len(c.get("parents") or []) > 1) for c in (cmp.get("commits") or [])
    ]
    if int(cmp.get("ahead_by") or 0) > len(commits):
        commits.append(CommitAusente("(commits não listados pela API)", False))
    return tuple(commits)


def coletar_version(
    leitura: Leitura, repositorio: str, ref: str, sleep: Callable[[float], None] = time.sleep
) -> str | None:
    """Conteúdo de ``VERSION`` na ``ref`` ou ``None`` se o arquivo não existir."""
    caminho = f"/repos/{repositorio}/contents/VERSION?ref={urllib.parse.quote(ref, safe='')}"
    texto = _obter(leitura, caminho, sleep, aceitar="application/vnd.github.raw", ausente_ok=True)
    return None if texto is None else str(texto).strip()


def coletar_prs_duplicados(
    leitura: Leitura, repositorio: str, base: str, numero: int, sleep: Callable[[float], None] = time.sleep
) -> tuple[int, ...]:
    head = urllib.parse.quote(f"{repositorio.split('/')[0]}:{BRANCH_ORIGEM}", safe="")
    prs = _paginar(
        leitura, f"/repos/{repositorio}/pulls?state=open&base={urllib.parse.quote(base, safe='')}&head={head}", sleep
    )
    return tuple(sorted(int(p["number"]) for p in prs if int(p["number"]) != numero))


def coletar_reviews_app(
    leitura: Leitura, repositorio: str, numero: int, login_app: str, sleep: Callable[[float], None] = time.sleep
) -> tuple[ReviewApp, ...]:
    """Reviews APPROVED do App no PR (as descartadas aparecem como DISMISSED e ficam de fora)."""
    if not login_app:
        return ()
    revs = _paginar(leitura, f"/repos/{repositorio}/pulls/{numero}/reviews", sleep)
    return tuple(
        ReviewApp(int(r["id"]), str(r.get("commit_id") or ""))
        for r in revs
        if r.get("state") == "APPROVED" and _mesmo_login(_login(r.get("user")), login_app)
    )


def coletar_estado_irmaos(
    leitura: Leitura, sleep: Callable[[float], None] = time.sleep
) -> Irmaos:
    """Executa o ``irmaos_dsp`` com a leitura (com retry). Falha fechada se a API falhar."""

    def cliente(caminho: str) -> Any:
        return _obter(leitura, caminho, sleep)

    try:
        r = irmaos_dsp.avaliar(irmaos_dsp.coletar(cliente))
    except ErroApi as erro:
        return Irmaos(False, (), f"Não foi possível consultar os irmãos ({erro}).")
    return Irmaos(r["aprovado"], tuple((p["repositorio"], p["motivo"]) for p in r["pendentes"]), r["motivo"])


# ---------------------------------------------------------------------------
# Manifesto
# ---------------------------------------------------------------------------


class ErroManifesto(Exception):
    """Manifesto ausente, ilegível ou fora do schema."""


def carregar_manifesto(
    caminho: Path | str = CAMINHO_MANIFESTO, caminho_schema: Path | str = CAMINHO_SCHEMA_MANIFESTO
) -> dict[str, Any]:
    """Lê ``config/manifesto.yaml`` e valida contra ``schema/manifesto.schema.json``."""
    try:
        dados = yaml.safe_load(Path(caminho).read_text(encoding="utf-8"))
        schema = json.loads(Path(caminho_schema).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError, ValueError) as erro:
        raise ErroManifesto(f"manifesto ou schema ilegível ({type(erro).__name__})") from None
    erros = sorted(Draft202012Validator(schema).iter_errors(dados), key=lambda x: list(x.absolute_path))
    if erros:
        onde = "/".join(str(p) for p in erros[0].absolute_path) or "(raiz)"
        raise ErroManifesto(f"manifesto inválido em {onde}: {erros[0].message}")
    return dados


def espera_checks_min(manifesto: Mapping[str, Any], ambiente: str) -> float:
    cfg = (manifesto.get("ambientes") or {}).get(ambiente) or {}
    valor = cfg.get("espera_checks_min", ESPERA_CHECKS_MIN_PADRAO)
    return float(valor)


# ---------------------------------------------------------------------------
# Orquestração da avaliação
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Config:
    repositorio: str
    numero: int
    ambiente: str
    login_app: str = ""
    run_id: str | None = None
    sufixos_host: tuple[str, ...] = SUFIXOS_HOST_PADRAO
    intervalo_checks_s: float = INTERVALO_CHECKS_S

    @staticmethod
    def de_ambiente(env: Mapping[str, str]) -> "Config":
        def obrigatorio(nome: str) -> str:
            valor = env.get(nome, "").strip()
            if not valor:
                raise ValueError(f"variável {nome} ausente")
            return valor

        try:
            numero = int(obrigatorio("PR_NUMBER"))
        except ValueError:
            raise ValueError("PR_NUMBER inválido") from None
        extras = tuple(s.strip() for s in env.get("SUFIXOS_HOST_INTERNOS", "").split(",") if s.strip())
        return Config(
            repositorio=obrigatorio("GITHUB_REPOSITORY"),
            numero=numero,
            ambiente=obrigatorio("AMBIENTE"),
            login_app=env.get("APP_LOGIN", "").strip(),
            run_id=env.get("GITHUB_RUN_ID") or None,
            sufixos_host=tuple(dict.fromkeys(SUFIXOS_HOST_PADRAO + extras)),
            intervalo_checks_s=float(env.get("ESPERA_INTERVALO_S") or INTERVALO_CHECKS_S),
        )


def irmaos_do_ambiente(env: Mapping[str, str], repositorio: str) -> Irmaos | None:
    """Lê a saída do passo ``python -m rerdeploy.irmaos_dsp`` (variáveis ``IRMAOS_*``).

    Fora do ``dsp-core`` devolve ``None`` (R6 não se aplica). Sem resultado válido, falha fechada.
    """
    if repositorio != REPOSITORIO_DSP_CORE:
        return None
    aprovado = env.get("IRMAOS_APROVADO", "").strip().lower()
    motivo = " ".join(env.get("IRMAOS_MOTIVO", "").split())
    if aprovado not in ("true", "false"):
        return Irmaos(False, (), "Check_Irmaos_DSP não produziu resultado.")
    try:
        brutos = json.loads(env.get("IRMAOS_PENDENTES") or "[]")
        pendentes = tuple((str(p["repositorio"]), str(p["motivo"])) for p in brutos)
    except (ValueError, KeyError, TypeError):
        return Irmaos(False, (), "Check_Irmaos_DSP devolveu pendentes ilegíveis.")
    return Irmaos(aprovado == "true", pendentes, motivo)


def carregar_autorizados_do_infra(
    leitor_infra: infra_config.ClienteHttp, sleep: Callable[[float], None] = time.sleep
) -> tuple[frozenset[str], bool]:
    """Lê ``dsp/deploy-config/autorizados.yaml``. Devolve (logins, disponível)."""

    @dataclass(frozen=True)
    class _Resposta:
        status: int
        corpo: bytes

    class _ComRetry:
        # O cliente do infra_config não devolve cabeçalhos: 5xx e 429 são repetidos,
        # mas 403 por limite de taxa não é distinguido.
        def get(self, url: str, cabecalhos: Mapping[str, str]) -> _Resposta:
            def uma() -> RespostaHttp:
                r = leitor_infra.get(url, cabecalhos)
                return RespostaHttp(r.status, {}, r.corpo)

            r = chamar_com_retry(uma, sleep=sleep)
            return _Resposta(r.status, r.corpo)

    try:
        texto = infra_config.ler_arquivo(_ComRetry(), infra_config.REPOSITORIO_INFRA, infra_config.CAMINHO_AUTORIZADOS_DSP)
        return infra_config.carregar_autorizados(texto), True
    except infra_config.ErroInfraConfig:
        return frozenset(), False


def montar_entrada(
    config: Config,
    leitura: Leitura,
    manifesto: Mapping[str, Any],
    autorizados: frozenset[str],
    autorizados_disponiveis: bool,
    irmaos: Irmaos | None,
    sleep: Callable[[float], None] = time.sleep,
) -> EntradaPromocao:
    """Coleta tudo pela API (só GET) e monta a entrada de ``avaliar``."""
    repo = config.repositorio
    base_esperada = f"release/{config.ambiente}"
    pr = coletar_pr(leitura, repo, config.numero, sleep)
    commits, truncado = coletar_commits(leitura, repo, config.numero, autorizados, sleep)
    espera = espera_checks_min(manifesto, config.ambiente)
    checks = aguardar_checks(
        lambda: coletar_checks(leitura, repo, pr["head_sha"], config.run_id, sleep),
        espera,
        sleep,
        config.intervalo_checks_s,
    )
    return EntradaPromocao(
        repositorio=repo,
        ambiente=config.ambiente,
        numero=config.numero,
        autor=pr["autor"],
        base=pr["base"],
        head_ref=pr["head_ref"],
        base_repositorio=pr["base_repositorio"],
        head_repositorio=pr["head_repositorio"],
        head_sha=pr["head_sha"],
        mergeable=pr["mergeable"],
        commits=commits,
        commits_truncados=truncado,
        arquivos=coletar_arquivos(leitura, repo, config.numero, sleep),
        checks=checks,
        commits_ausentes_em_develop=coletar_ausentes_em_develop(leitura, repo, base_esperada, sleep),
        version_base=coletar_version(leitura, repo, base_esperada, sleep),
        version_head=coletar_version(leitura, repo, pr["head_sha"], sleep),
        autorizados=autorizados,
        autorizados_disponiveis=autorizados_disponiveis,
        manifesto=manifesto,
        login_app=config.login_app,
        irmaos=irmaos,
        prs_duplicados=coletar_prs_duplicados(leitura, repo, base_esperada, config.numero, sleep),
        reviews_app=coletar_reviews_app(leitura, repo, config.numero, config.login_app, sleep),
    )


# ---------------------------------------------------------------------------
# Decisão e ações (escrita)
# ---------------------------------------------------------------------------


class ErroAcao(Exception):
    """Ação recusada pela guarda (a decisão não a permite)."""


@dataclass(frozen=True)
class Decisao:
    """O que o passo de avaliação decidiu. Os passos seguintes confirmam contra o PR atual."""

    repositorio: str
    numero: int
    ambiente: str
    head_sha: str
    base: str
    head_ref: str
    autor: str
    login_app: str
    aprovar: bool
    descartar: bool

    def salvar(self, caminho: Path | str) -> None:
        Path(caminho).write_text(json.dumps(asdict(self), ensure_ascii=False), encoding="utf-8", newline="\n")

    @staticmethod
    def carregar(caminho: Path | str) -> "Decisao":
        return Decisao(**json.loads(Path(caminho).read_text(encoding="utf-8")))


def decidir(entrada: EntradaPromocao, resultado: Resultado) -> Decisao:
    """Monta a decisão. Descarta a review do App se ela ficou velha ou se não aprova mais."""
    velhas = [r for r in entrada.reviews_app if r.commit_id != entrada.head_sha]
    descartar = bool(velhas) or (not resultado.aprovar and bool(entrada.reviews_app))
    return Decisao(
        repositorio=entrada.repositorio,
        numero=entrada.numero,
        ambiente=entrada.ambiente,
        head_sha=entrada.head_sha,
        base=entrada.base,
        head_ref=entrada.head_ref,
        autor=entrada.autor,
        login_app=entrada.login_app,
        aprovar=resultado.aprovar,
        descartar=descartar,
    )


def _guardar(decisao: Decisao, atual: Mapping[str, Any], exigir_aprovar: bool = True) -> None:
    """Confere no código (28.14, 13.6, 22.3) e contra o PR atual antes de escrever."""
    if exigir_aprovar and not decisao.aprovar:
        raise ErroAcao("a avaliação não liberou a aprovação")
    base_esperada = f"release/{decisao.ambiente}"
    if atual["base"] != base_esperada or atual["head_ref"] != BRANCH_ORIGEM:
        raise ErroAcao(f"o PR não vai de {BRANCH_ORIGEM} para {base_esperada}")
    if atual["head_repositorio"] != atual["base_repositorio"]:
        raise ErroAcao("o head vem de outro repositório")
    if atual["head_sha"] != decisao.head_sha:
        raise ErroAcao("o head do PR mudou desde a avaliação")
    if _mesmo_login(atual["autor"], decisao.login_app) or _mesmo_login(decisao.autor, decisao.login_app):
        raise ErroAcao("o App não aprova nem mescla PR de própria autoria")


def publicar_comentario(
    leitura: Leitura,
    escrita: Escrita,
    repositorio: str,
    numero: int,
    texto: str,
    autor_comentario: str = AUTOR_COMENTARIO_PADRAO,
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Cria o comentário único ou atualiza o existente (achado pelo marcador). Devolve a ação."""
    existentes = _paginar(leitura, f"/repos/{repositorio}/issues/{numero}/comments", sleep, max_paginas=20)
    for c in existentes:
        if MARCADOR in str(c.get("body") or "") and _mesmo_login(_login(c.get("user")), autor_comentario):
            _enviar(escrita, "PATCH", f"/repos/{repositorio}/issues/comments/{int(c['id'])}", {"body": texto}, sleep)
            return "atualizado"
    _enviar(escrita, "POST", f"/repos/{repositorio}/issues/{numero}/comments", {"body": texto}, sleep)
    return "criado"


def descartar_reviews_app(
    leitura: Leitura,
    escrita: Escrita,
    decisao: Decisao,
    atual: Mapping[str, Any],
    sleep: Callable[[float], None] = time.sleep,
) -> list[int]:
    """Descarta reviews APPROVED do App: todas se ``aprovar`` é falso, só as velhas se é verdadeiro."""
    reviews = coletar_reviews_app(leitura, decisao.repositorio, decisao.numero, decisao.login_app, sleep)
    alvos = [r for r in reviews if not decisao.aprovar or r.commit_id != atual["head_sha"]]
    for r in alvos:
        _enviar(
            escrita,
            "PUT",
            f"/repos/{decisao.repositorio}/pulls/{decisao.numero}/reviews/{r.id}/dismissals",
            {"message": "Aprovação descartada: a Verificacao_Promocao reavaliou o PR.", "event": "DISMISS"},
            sleep,
        )
    return [r.id for r in alvos]


def aprovar_pr(
    leitura: Leitura,
    escrita: Escrita,
    decisao: Decisao,
    atual: Mapping[str, Any],
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Aprova o PR como App, só se a decisão permite e o head é o avaliado. Idempotente."""
    _guardar(decisao, atual)
    reviews = coletar_reviews_app(leitura, decisao.repositorio, decisao.numero, decisao.login_app, sleep)
    if any(r.commit_id == decisao.head_sha for r in reviews):
        return "já aprovado"
    _enviar(
        escrita,
        "POST",
        f"/repos/{decisao.repositorio}/pulls/{decisao.numero}/reviews",
        {
            "event": "APPROVE",
            "commit_id": decisao.head_sha,
            "body": "Aprovação automática: todas as regras da Verificacao_Promocao passaram.",
        },
        sleep,
    )
    return "aprovado"


def mesclar_pr(
    escrita: Escrita,
    decisao: Decisao,
    atual: Mapping[str, Any],
    sleep: Callable[[float], None] = time.sleep,
) -> str:
    """Mescla o PR por merge commit (sem ``--admin``), exigindo que o head seja o avaliado."""
    _guardar(decisao, atual)
    _enviar(
        escrita,
        "PUT",
        f"/repos/{decisao.repositorio}/pulls/{decisao.numero}/merge",
        {"merge_method": "merge", "sha": decisao.head_sha},
        sleep,
    )
    return "mesclado"


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def _gravar_saida(nome: str, valor: str, caminho: str | None) -> None:
    if caminho:
        with open(caminho, "a", encoding="utf-8", newline="\n") as f:
            f.write(f"{nome}={valor}\n")


def executar_avaliacao(
    config: Config,
    leitura: Leitura,
    escrita: Escrita,
    leitor_infra: infra_config.ClienteHttp,
    manifesto: Mapping[str, Any],
    irmaos: Irmaos | None,
    sleep: Callable[[float], None] = time.sleep,
) -> tuple[EntradaPromocao, Resultado, Decisao, str]:
    """Coleta, avalia e publica o comentário único. Não aprova nem mescla."""
    autorizados, disponiveis = carregar_autorizados_do_infra(leitor_infra, sleep)
    entrada = montar_entrada(config, leitura, manifesto, autorizados, disponiveis, irmaos, sleep)
    resultado = avaliar(entrada)
    texto = resumo(entrada, resultado, config.sufixos_host)
    publicar_comentario(leitura, escrita, config.repositorio, config.numero, texto, sleep=sleep)
    return entrada, resultado, decidir(entrada, resultado), texto


def _cmd_avaliar(env: Mapping[str, str]) -> int:
    config = Config.de_ambiente(env)
    manifesto = carregar_manifesto(env.get("MANIFESTO_CAMINHO") or CAMINHO_MANIFESTO)
    github = ClienteGithub(env.get("GITHUB_TOKEN", ""))
    infra = infra_config.ClienteUrllib(env.get("INFRA_TOKEN", ""))
    irmaos = irmaos_do_ambiente(env, config.repositorio)
    _, resultado, decisao, texto = executar_avaliacao(config, github, github, infra, manifesto, irmaos)
    decisao.salvar(env["PROMOCAO_DECISAO"])
    saida = env.get("GITHUB_OUTPUT")
    _gravar_saida("aprovar", "true" if decisao.aprovar else "false", saida)
    _gravar_saida("descartar", "true" if decisao.descartar else "false", saida)
    print(texto)
    resumo_job = env.get("GITHUB_STEP_SUMMARY")
    if resumo_job:
        with open(resumo_job, "a", encoding="utf-8", newline="\n") as f:
            f.write(texto)
    for r in resultado.falhas:
        print(f"{r.id} falhou: {sanitizar(r.motivo, config.sufixos_host)}", file=sys.stderr)
    return 0


def _cmd_acao(nome: str, env: Mapping[str, str]) -> int:
    decisao = Decisao.carregar(env["PROMOCAO_DECISAO"])
    github = ClienteGithub(env.get("APP_TOKEN", ""))
    atual = coletar_pr(github, decisao.repositorio, decisao.numero)
    try:
        if nome == "descartar":
            ids = descartar_reviews_app(github, github, decisao, atual)
            print(f"Reviews do App descartadas: {len(ids)}")
        elif nome == "aprovar":
            print(f"Aprovação: {aprovar_pr(github, github, decisao, atual)}")
        else:
            print(f"Merge: {mesclar_pr(github, decisao, atual)}")
    except ErroAcao as erro:
        print(f"Ação recusada: {erro}", file=sys.stderr)
        return 1
    return 0


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="rerdeploy.promocao", description=__doc__.splitlines()[0])
    parser.add_argument("comando", choices=("avaliar", "descartar", "aprovar", "mesclar"))
    args = parser.parse_args(argv)
    ambiente = dict(os.environ) if env is None else dict(env)
    try:
        if "PROMOCAO_DECISAO" not in ambiente:
            raise ValueError("variável PROMOCAO_DECISAO ausente")
        if args.comando == "avaliar":
            return _cmd_avaliar(ambiente)
        return _cmd_acao(args.comando, ambiente)
    except (ValueError, ErroManifesto, OSError, KeyError, TypeError) as erro:
        print(f"Entrada ou configuração inválida: {type(erro).__name__}: {erro}", file=sys.stderr)
        return 2
    except ErroApi as erro:
        print(f"Falha na API do GitHub: {erro}", file=sys.stderr)
        return 3


if __name__ == "__main__":
    sys.exit(main())
