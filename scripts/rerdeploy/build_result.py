"""Montagem e validação do ``build-result.json`` do Adaptador_Build do DSP.

As funções de montagem e validação são puras. A leitura dos Digests
(``docker inspect``) e dos SHAs dos irmãos (``git rev-parse``) passa por um
executor de comandos injetável, para teste sem Docker nem Git.

Uso (a partir de ``scripts/``)::

    python -m rerdeploy.build_result --repositorio <dono/repo> --commit <SHA> \\
        --branch release/dev --run-id <id> --versao 0.0.5 --tag 0.0.5-dev \\
        --owner <dono-minusculo> --saida build-result.json
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Callable, Mapping, Sequence

from jsonschema import Draft202012Validator

CAMINHO_SCHEMA = Path(__file__).resolve().parent / "schema" / "build-result.schema.json"
REGISTRY = "ghcr.io"
IMAGENS_DSP = (
    "dsp-db",
    "dsp-geoserver-db",
    "dsp-backend",
    "dsp-frontend",
    "dsp-gateway",
    "dsp-geoserver-exhibition",
    "dsp-geoserver-download",
    "dsp-job-migration",
    "dsp-job-geo-file-generation",
)
# Irmão -> pasta, relativa à pasta do ``core`` no checkout do docker-build.yaml.
IRMAOS_DSP = {
    "dsp-backend": "../backend",
    "dsp-frontend": "../frontend",
    "dsp-job-data-migration": "../job-data-migration",
    "dsp-job-geo-file-generation": "../job-geo-file-generation",
}
PADRAO_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
PADRAO_SHA = re.compile(r"^[0-9a-f]{40}$")

# Recebe o comando e a pasta de execução e devolve a saída padrão.
Executor = Callable[[Sequence[str], "str | None"], str]


class BuildResultErro(Exception):
    """Falha ao montar ou validar o resultado do build."""


def executar_comando(comando: Sequence[str], cwd: "str | None" = None) -> str:
    """Executor padrão: roda o comando e devolve a saída padrão."""
    try:
        r = subprocess.run(
            list(comando), cwd=cwd, capture_output=True, text=True, check=True
        )
    except (subprocess.CalledProcessError, OSError) as e:
        detalhe = getattr(e, "stderr", "") or str(e)
        raise BuildResultErro(
            f"falha ao executar {' '.join(comando)}: {detalhe.strip()}"
        ) from e
    return r.stdout


def extrair_digest(saida_repo_digest: str, imagem: str) -> str:
    """Extrai o Digest de ``<imagem>@sha256:...`` (saída do ``docker inspect``).

    ``imagem`` é o nome completo sem tag (``ghcr.io/<dono>/<serviço>``). Falha se
    a saída estiver vazia, for de outra imagem ou o Digest não casar o padrão.
    """
    texto = (saida_repo_digest or "").strip()
    if not texto:
        raise BuildResultErro(f"{imagem}: RepoDigest vazio")
    repo, separador, digest = texto.partition("@")
    if not separador:
        raise BuildResultErro(f"{imagem}: RepoDigest sem '@': {texto!r}")
    if repo != imagem:
        raise BuildResultErro(
            f"{imagem}: RepoDigest pertence a outra imagem ({repo!r})"
        )
    if not PADRAO_DIGEST.match(digest):
        raise BuildResultErro(f"{imagem}: Digest mal formado: {digest!r}")
    return digest


def montar(
    *,
    repositorio: str,
    commit: str,
    branch: str,
    run_id: int,
    versao: str,
    tag: str,
    imagens: Sequence[Mapping[str, str]],
    irmaos: Mapping[str, str],
) -> dict:
    """Monta o dicionário do ``build-result.json`` e o valida."""
    dados = {
        "versao_esquema": 1,
        "repositorio": repositorio,
        "commit": commit,
        "branch": branch,
        "run_id": run_id,
        "versao": versao,
        "tag": tag,
        "imagens": [dict(i) for i in imagens],
        "irmaos": dict(irmaos),
    }
    validar(dados)
    return dados


def validar(dados: object) -> None:
    """Valida contra o schema; levanta ``BuildResultErro`` listando os erros."""
    schema = json.loads(CAMINHO_SCHEMA.read_text(encoding="utf-8"))
    erros = sorted(
        Draft202012Validator(schema).iter_errors(dados),
        key=lambda e: list(e.absolute_path),
    )
    if erros:
        msgs = "; ".join(
            f"{'/'.join(str(p) for p in e.absolute_path) or '<raiz>'}: {e.message}"
            for e in erros
        )
        raise BuildResultErro(f"build-result inválido: {msgs}")


def ler_digests(
    owner: str,
    tag: str,
    servicos: Sequence[str] = IMAGENS_DSP,
    executor: Executor = executar_comando,
) -> list[dict]:
    """Lê o Digest de cada imagem publicada com ``docker inspect`` (decisão 25)."""
    imagens = []
    for servico in servicos:
        nome = f"{REGISTRY}/{owner}/{servico}"
        saida = executor(
            ["docker", "inspect", "--format", "{{index .RepoDigests 0}}", f"{nome}:{tag}"],
            None,
        )
        imagens.append(
            {"servico": servico, "imagem": nome, "digest": extrair_digest(saida, nome)}
        )
    return imagens


def ler_shas_irmaos(
    pastas: Mapping[str, str] = IRMAOS_DSP,
    base: "str | None" = None,
    executor: Executor = executar_comando,
) -> dict:
    """Lê o SHA do checkout de cada irmão (``git -C <pasta> rev-parse HEAD``)."""
    shas = {}
    for irmao, pasta in pastas.items():
        caminho = str(Path(base, pasta)) if base else pasta
        sha = executor(["git", "-C", caminho, "rev-parse", "HEAD"], None).strip()
        if not PADRAO_SHA.match(sha):
            raise BuildResultErro(f"{irmao}: SHA inválido: {sha!r}")
        shas[irmao] = sha
    return shas


def gerar(
    *,
    repositorio: str,
    commit: str,
    branch: str,
    run_id: int,
    versao: str,
    tag: str,
    owner: str,
    saida: "str | Path",
    base: "str | None" = None,
    executor: Executor = executar_comando,
) -> dict:
    """Lê Digests e SHAs, valida e só então grava o arquivo (UTF-8, sem BOM)."""
    dados = montar(
        repositorio=repositorio,
        commit=commit,
        branch=branch,
        run_id=run_id,
        versao=versao,
        tag=tag,
        imagens=ler_digests(owner, tag, executor=executor),
        irmaos=ler_shas_irmaos(base=base, executor=executor),
    )
    Path(saida).write_text(
        json.dumps(dados, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    return dados


def main(argv: "Sequence[str] | None" = None) -> int:
    p = argparse.ArgumentParser(prog="rerdeploy.build_result", description=__doc__.splitlines()[0])
    p.add_argument("--repositorio", required=True)
    p.add_argument("--commit", required=True)
    p.add_argument("--branch", required=True)
    p.add_argument("--run-id", required=True, type=int)
    p.add_argument("--versao", required=True)
    p.add_argument("--tag", required=True)
    p.add_argument("--owner", required=True, help="dono do GHCR, em minúsculas")
    p.add_argument("--base", default=None, help="pasta do core, base das pastas dos irmãos")
    p.add_argument("--saida", default="build-result.json")
    a = p.parse_args(argv)
    try:
        gerar(
            repositorio=a.repositorio,
            commit=a.commit,
            branch=a.branch,
            run_id=a.run_id,
            versao=a.versao,
            tag=a.tag,
            owner=a.owner,
            saida=a.saida,
            base=a.base,
        )
    except BuildResultErro as e:
        print(f"erro: {e}", file=sys.stderr)
        return 1
    print(f"build-result gravado em {a.saida}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
