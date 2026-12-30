"""Montagem determinística do PR de infraestrutura (branch, título, corpo e plano).

Funções puras: sem rede e sem acesso ao Git.
"""

from __future__ import annotations

from typing import Iterable, Mapping, Sequence

ROTULOS = ("deploy-automatico", "env-dev")
LIMITE_SERVICOS_NA_BRANCH = 3
IRMAOS_DSP = (
    "dsp-backend",
    "dsp-frontend",
    "dsp-job-data-migration",
    "dsp-job-geo-file-generation",
)


def _imagens_ordenadas(imagens: Sequence[Mapping[str, str]]) -> list[Mapping[str, str]]:
    if not imagens:
        raise ValueError("imagens: a lista não pode ser vazia")
    return sorted(imagens, key=lambda i: i["servico"])


def nome_branch(produto: str, ambiente: str, imagens: Sequence[Mapping[str, str]]) -> str:
    """``chore/<produto>-<ambiente>-<serviço>`` (serviços em ordem alfabética).

    Acima de 3 serviços usa ``chore/<produto>-<ambiente>-lote-<tag>``, com a tag
    do primeiro serviço em ordem alfabética.
    """
    ordenadas = _imagens_ordenadas(imagens)
    base = f"chore/{produto}-{ambiente}"
    if len(ordenadas) > LIMITE_SERVICOS_NA_BRANCH:
        return f"{base}-lote-{ordenadas[0]['tag']}"
    return base + "-" + "-".join(i["servico"] for i in ordenadas)


def titulo(produto: str, ambiente: str, imagens: Sequence[Mapping[str, str]]) -> str:
    """``chore(<produto>-<ambiente>): <serviço> <tag>[, <serviço> <tag>...]``."""
    itens = ", ".join(f"{i['servico']} {i['tag']}" for i in _imagens_ordenadas(imagens))
    return f"chore({produto}-{ambiente}): {itens}"


def corpo(
    contrato: Mapping[str, object],
    digests_anteriores: Mapping[str, str],
    shas_irmaos: Mapping[str, str] | None = None,
) -> str:
    """Corpo do PR com Digest novo e anterior de cada serviço.

    ``digests_anteriores``: ``servico -> digest anterior`` (ou tag anterior).
    ``shas_irmaos``: obrigatório no DSP (``repositório -> SHA``, os 4 irmãos).
    """
    produto = str(contrato["produto"])
    ambiente = str(contrato["ambiente"])
    imagens = _imagens_ordenadas(contrato["imagens"])  # type: ignore[arg-type]
    if produto == "dsp":
        if not shas_irmaos or any(r not in shas_irmaos for r in IRMAOS_DSP):
            raise ValueError("shas_irmaos: informe o SHA dos 4 irmãos do DSP")

    partes = [
        "## Ambiente",
        ambiente,
        "",
        "## Produto",
        produto,
        "",
    ]
    for img in imagens:
        servico = img["servico"]
        anterior = digests_anteriores.get(servico, "não registrado")
        partes += [
            f"## Serviço: {servico}",
            f"- **Versão:** {img['tag']}",
            f"- **Digest novo:** {img['digest']}",
            f"- **Digest anterior (rollback):** {anterior}",
            "",
        ]
    partes += [
        "## Origem",
        f"- Repositório: {contrato['repositorio_origem']}",
        f"- Commit de merge: {contrato['commit_origem']}",
        f"- Run do build: {contrato['run_id']}",
        "",
    ]
    if produto == "dsp":
        partes.append("## SHAs dos irmãos")
        partes += [f"- {r}: {shas_irmaos[r]}" for r in IRMAOS_DSP]  # type: ignore[index]
        partes.append("")
    partes += [
        "## Como reverter",
        "Reverter este PR (`git revert`) ou gravar o Digest anterior acima no mesmo campo.",
        "",
    ]
    return "\n".join(partes)


def planejar(
    branch: str,
    prs_abertos: Iterable[str | Mapping[str, str]],
    diff_vazio: bool,
) -> str:
    """Devolve ``"nada"``, ``"atualizar"`` ou ``"criar"``.

    ``prs_abertos``: nomes de branch (ou dicionários com ``headRefName``) dos PRs abertos.
    Nunca devolve ``criar`` se já existe PR aberto para a mesma branch.
    """
    if diff_vazio:
        return "nada"
    cabecas = {p if isinstance(p, str) else p.get("headRefName") for p in prs_abertos}
    return "atualizar" if branch in cabecas else "criar"
