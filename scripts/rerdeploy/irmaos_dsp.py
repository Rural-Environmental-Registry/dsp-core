"""Check_Irmaos_DSP: verifica se os repositórios irmãos do DSP estão prontos para a promoção.

Para cada irmão, o check exige que:
1. não haja PR aberto de ``develop`` para ``release/dev``;
2. a branch ``release/dev`` exista;
3. os checks do último commit de ``release/dev`` estejam verdes
   (irmão sem check conta como verde; check pendente ou com falha reprova).

``avaliar`` é pura. ``coletar`` usa a API REST do GitHub (somente GET) por meio de
um cliente injetável. O módulo não comenta no PR: devolve as saídas ``aprovado``,
``pendentes`` (JSON) e ``motivo`` (texto), e escreve o resumo do job.
"""
from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Callable, Mapping, Sequence

ORGANIZACAO = "Rural-Environmental-Registry"
IRMAOS = (
    "dsp-backend",
    "dsp-frontend",
    "dsp-job-data-migration",
    "dsp-job-geo-file-generation",
)
BRANCH_PROMOCAO = "release/dev"
BRANCH_ORIGEM = "develop"
API = "https://api.github.com"

# Conclusões de check run que contam como verde.
CONCLUSOES_VERDES = frozenset({"success", "neutral", "skipped"})

Cliente = Callable[[str], Any]


class ErroApi(Exception):
    """Falha ao consultar a API; ``status`` é o código HTTP (0 se não houver resposta)."""

    def __init__(self, status: int, caminho: str):
        super().__init__(f"HTTP {status} em {caminho}")
        self.status = status
        self.caminho = caminho


def _limpar(texto: str) -> str:
    """Remove quebras de linha e espaços repetidos (saída em uma linha)."""
    return re.sub(r"\s+", " ", str(texto)).strip()


def _motivos_do_irmao(estado: Mapping[str, Any]) -> list[str]:
    motivos: list[str] = []
    prs = list(estado.get("prs_abertos") or [])
    if prs:
        numeros = ", ".join(f"#{n}" for n in prs)
        motivos.append(f"PR aberto de {BRANCH_ORIGEM} para {BRANCH_PROMOCAO} ({numeros})")
    if not estado.get("branch_existe", False):
        motivos.append(f"a branch {BRANCH_PROMOCAO} não existe")
        return motivos  # sem branch não há commit para avaliar os checks
    falhas: list[str] = []
    pendentes: list[str] = []
    for check in estado.get("checks") or []:
        nome = _limpar(check.get("nome") or "sem nome")
        if check.get("status") != "completed":
            pendentes.append(nome)
        elif check.get("conclusao") not in CONCLUSOES_VERDES:
            falhas.append(nome)
    if falhas:
        motivos.append("check com falha: " + ", ".join(falhas))
    if pendentes:
        motivos.append("check pendente: " + ", ".join(pendentes))
    return motivos


def avaliar(estados: Mapping[str, Mapping[str, Any]]) -> dict[str, Any]:
    """Avalia o estado dos irmãos.

    ``estados`` mapeia o nome do repositório para um dicionário com:
    ``prs_abertos`` (lista de números de PR de develop para release/dev),
    ``branch_existe`` (bool) e ``checks`` (lista de ``{"nome", "status", "conclusao"}``
    do último commit de release/dev; ``status`` ``completed`` indica check concluído).

    Devolve ``{"aprovado": bool, "pendentes": [{"repositorio", "motivo"}], "motivo": str}``.
    """
    pendentes = []
    for repo in sorted(estados):
        motivos = _motivos_do_irmao(estados[repo])
        if motivos:
            pendentes.append({"repositorio": repo, "motivo": "; ".join(motivos)})
    if pendentes:
        motivo = " | ".join(f"{p['repositorio']}: {p['motivo']}" for p in pendentes)
    else:
        motivo = "Todos os irmãos estão prontos."
    return {"aprovado": not pendentes, "pendentes": pendentes, "motivo": motivo}


def _situacao_status_legado(state: str) -> tuple[str, str | None]:
    if state == "success":
        return "completed", "success"
    if state in ("failure", "error"):
        return "completed", "failure"
    return "in_progress", None


def coletar(
    cliente: Cliente,
    repositorios: Sequence[str] = IRMAOS,
    organizacao: str = ORGANIZACAO,
) -> dict[str, dict[str, Any]]:
    """Coleta o estado de cada irmão pela API. ``cliente(caminho)`` devolve o JSON da resposta."""
    estados: dict[str, dict[str, Any]] = {}
    for repo in repositorios:
        base = f"/repos/{organizacao}/{repo}"
        head = urllib.parse.quote(f"{organizacao}:{BRANCH_ORIGEM}", safe="")
        base_pr = urllib.parse.quote(BRANCH_PROMOCAO, safe="")
        prs = cliente(f"{base}/pulls?state=open&base={base_pr}&head={head}&per_page=100")
        estado: dict[str, Any] = {
            "prs_abertos": [p["number"] for p in prs],
            "branch_existe": True,
            "checks": [],
        }
        try:
            branch = cliente(f"{base}/branches/{urllib.parse.quote(BRANCH_PROMOCAO, safe='')}")
        except ErroApi as erro:
            if erro.status != 404:
                raise
            estado["branch_existe"] = False
            estados[repo] = estado
            continue
        sha = branch["commit"]["sha"]
        runs = cliente(f"{base}/commits/{sha}/check-runs?per_page=100")
        for run in runs.get("check_runs", []):
            estado["checks"].append(
                {"nome": run.get("name"), "status": run.get("status"), "conclusao": run.get("conclusion")}
            )
        status = cliente(f"{base}/commits/{sha}/status?per_page=100")
        for item in status.get("statuses", []):
            situacao, conclusao = _situacao_status_legado(item.get("state", ""))
            estado["checks"].append({"nome": item.get("context"), "status": situacao, "conclusao": conclusao})
        estados[repo] = estado
    return estados


def cliente_http(token: str | None = None, timeout: int = 30) -> Cliente:
    """Cliente GET da API do GitHub com a biblioteca padrão."""

    def obter(caminho: str) -> Any:
        cabecalhos = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "rerdeploy-check-irmaos-dsp",
        }
        if token:
            cabecalhos["Authorization"] = f"Bearer {token}"
        requisicao = urllib.request.Request(API + caminho, headers=cabecalhos, method="GET")
        try:
            with urllib.request.urlopen(requisicao, timeout=timeout) as resposta:  # noqa: S310
                return json.load(resposta)
        except urllib.error.HTTPError as erro:
            raise ErroApi(erro.code, caminho.split("?")[0]) from erro
        except urllib.error.URLError as erro:
            raise ErroApi(0, caminho.split("?")[0]) from erro

    return obter


def resumo_markdown(resultado: Mapping[str, Any]) -> str:
    """Resumo do job (``$GITHUB_STEP_SUMMARY``)."""
    linhas = ["## Check_Irmaos_DSP", ""]
    if resultado["aprovado"]:
        linhas.append("Todos os irmãos estão prontos para a promoção.")
    else:
        linhas.append("Há irmãos pendentes:")
        linhas.append("")
        for p in resultado["pendentes"]:
            linhas.append(f"- **{p['repositorio']}**: {p['motivo']}")
    return "\n".join(linhas) + "\n"


def _gravar_saidas(resultado: Mapping[str, Any], caminho: str | None) -> None:
    linhas = [
        f"aprovado={'true' if resultado['aprovado'] else 'false'}",
        f"pendentes={json.dumps(resultado['pendentes'], ensure_ascii=False, separators=(',', ':'))}",
        f"motivo={_limpar(resultado['motivo'])}",
    ]
    if caminho:
        with open(caminho, "a", encoding="utf-8", newline="\n") as f:
            f.write("\n".join(linhas) + "\n")


def main(cliente: Cliente | None = None) -> int:
    """Executa o check; grava as saídas antes de terminar. Retorna 1 se reprovado."""
    if cliente is None:
        cliente = cliente_http(os.environ.get("GITHUB_TOKEN"))
    try:
        resultado = avaliar(coletar(cliente))
    except ErroApi as erro:
        # Falha fechada: sem conseguir consultar, não aprova.
        resultado = {
            "aprovado": False,
            "pendentes": [],
            "motivo": f"Não foi possível consultar a API do GitHub ({erro}).",
        }
    print(resumo_markdown(resultado))
    caminho_resumo = os.environ.get("GITHUB_STEP_SUMMARY")
    if caminho_resumo:
        with open(caminho_resumo, "a", encoding="utf-8", newline="\n") as f:
            f.write(resumo_markdown(resultado))
    _gravar_saidas(resultado, os.environ.get("GITHUB_OUTPUT"))
    if not resultado["aprovado"]:
        print(resultado["motivo"], file=sys.stderr)
    return 0 if resultado["aprovado"] else 1


if __name__ == "__main__":
    sys.exit(main())
