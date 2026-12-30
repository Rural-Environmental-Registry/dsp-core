"""Edição por linhas do bloco ``images:`` de um ``kustomization.yaml``.

Decisão de projeto D3: nenhum parser YAML é usado, para que o diff fique mínimo
e os comentários, a ordem das entradas e o fim de linha (``\\n`` ou ``\\r\\n``)
sejam preservados. Só as linhas do bloco ``images:`` podem mudar.
"""

from __future__ import annotations

import re
from typing import Mapping

BRANCH_PADRAO = "release/dev"

_RE_BLOCO = re.compile(r"^images:\s*(#.*)?$")
_RE_ENTRADA = re.compile(r"^(\s*)-\s+name:\s*(\S+?)\s*$")
_RE_CAMPO = re.compile(r"^(\s+)(newName|digest|newTag):\s*(.*?)\s*$")
_RE_COMENTARIO = re.compile(r"^\s+#")
_RE_VERSAO = re.compile(r"^[0-9][0-9A-Za-z.+\-_]*$")


def _valor(bruto: str) -> str:
    """Remove comentário em linha e aspas de um valor de campo."""
    bruto = re.sub(r"\s+#.*$", "", bruto).strip()
    if len(bruto) >= 2 and bruto[0] == bruto[-1] and bruto[0] in "\"'":
        bruto = bruto[1:-1]
    return bruto


def _normaliza_digest(valor: str) -> str:
    valor = valor.strip()
    if valor and not valor.startswith("sha256:"):
        return "sha256:" + valor
    return valor


def _separa_eol(linha: str) -> tuple[str, str]:
    corpo = linha.rstrip("\r\n")
    return corpo, linha[len(corpo):]


def _versao_anterior(linhas_corpo: list[str]) -> str | None:
    """Primeira palavra do primeiro comentário da entrada, se parecer uma versão."""
    for linha in linhas_corpo:
        corpo, _ = _separa_eol(linha)
        if _RE_COMENTARIO.match(corpo):
            palavras = corpo.strip().lstrip("#").split()
            if palavras and _RE_VERSAO.match(palavras[0]):
                return palavras[0]
            return None
    return None


def _editar_entrada(
    entrada: list[str],
    nome: str,
    atualizacao: Mapping[str, str],
    pin: str,
    branch: str,
    eol: str,
) -> list[str]:
    """Devolve as linhas novas da entrada (primeira linha é o ``- name:``)."""
    cabecalho, corpo = entrada[0], entrada[1:]
    indent_cab = _RE_ENTRADA.match(_separa_eol(cabecalho)[0]).group(1)  # type: ignore[union-attr]

    digest_atual = tag_atual = None
    indent_campo = None
    for linha in corpo:
        m = _RE_CAMPO.match(_separa_eol(linha)[0])
        if not m:
            continue
        indent_campo = indent_campo or m.group(1)
        if m.group(2) == "digest":
            digest_atual = _normaliza_digest(_valor(m.group(3)))
        elif m.group(2) == "newTag":
            tag_atual = _valor(m.group(3))
    indent_campo = indent_campo or indent_cab + "  "

    if pin == "digest":
        novo_digest = _normaliza_digest(atualizacao["digest"])
        if digest_atual == novo_digest:
            return entrada
        tag_nova = atualizacao.get("tag", "")
        anterior_digest = digest_atual
        versao_ant = _versao_anterior(corpo)
        if anterior_digest:
            rollback = f"{versao_ant}, digest {anterior_digest}" if versao_ant else f"digest {anterior_digest}"
        elif tag_atual:
            rollback = tag_atual
        else:
            rollback = "sem versão anterior registrada"
        comentario = f"{indent_campo}# {tag_nova} ({branch}). Rollback: {rollback}{eol}"
        campo_novo = f"{indent_campo}digest: {novo_digest}{eol}"
    else:
        tag_nova = atualizacao["tag"]
        if tag_atual == tag_nova and digest_atual is None:
            return entrada
        comentario = None
        campo_novo = f"{indent_campo}newTag: {tag_nova}{eol}"

    resultado = [cabecalho]
    comentario_escrito = comentario is None
    campo_escrito = False
    for linha in corpo:
        texto, fim = _separa_eol(linha)
        m = _RE_CAMPO.match(texto)
        if _RE_COMENTARIO.match(texto) and pin == "digest" and not comentario_escrito:
            resultado.append(comentario)  # type: ignore[arg-type]
            comentario_escrito = True
            continue
        if m and m.group(2) in ("digest", "newTag"):
            if not comentario_escrito:
                resultado.append(comentario)  # type: ignore[arg-type]
                comentario_escrito = True
            if not campo_escrito:
                resultado.append(campo_novo)
                campo_escrito = True
            continue  # o campo do outro tipo de pin (ou duplicado) é removido
        resultado.append(linha)
    if not comentario_escrito:
        resultado.append(comentario)  # type: ignore[arg-type]
    if not campo_escrito:
        resultado.append(campo_novo)
    return resultado


def atualizar(
    texto: str,
    atualizacoes: Mapping[str, Mapping[str, str]],
    mapeamento: Mapping[str, Mapping[str, object]],
    branch_ambiente: str = BRANCH_PADRAO,
) -> str:
    """Aplica ``atualizacoes`` ao bloco ``images:`` de ``texto``.

    ``mapeamento``: ``nome_da_imagem -> {"pin": "digest" | "newTag", "automatico": bool}``.
    ``atualizacoes``: ``nome_da_imagem -> {"digest": "sha256:...", "tag": "..."}``.
    Imagens fora do mapeamento ou com ``automatico: false`` nunca são alteradas.
    """
    linhas = texto.splitlines(keepends=True)
    eol = "\r\n" if "\r\n" in texto else "\n"
    saida: list[str] = []
    i, n = 0, len(linhas)
    while i < n:
        corpo, _ = _separa_eol(linhas[i])
        saida.append(linhas[i])
        i += 1
        if not _RE_BLOCO.match(corpo):
            continue
        # Dentro do bloco: vai até a próxima linha de nível zero (não comentário).
        while i < n:
            corpo, _ = _separa_eol(linhas[i])
            if corpo and not corpo[0].isspace() and corpo[0] != "#":
                break
            m = _RE_ENTRADA.match(corpo)
            if not m:
                saida.append(linhas[i])
                i += 1
                continue
            j = i + 1
            while j < n:
                prox, _ = _separa_eol(linhas[j])
                if not prox.strip() or not prox[0].isspace() or _RE_ENTRADA.match(prox):
                    break
                j += 1
            entrada = linhas[i:j]
            nome = m.group(2).strip("\"'")
            info = mapeamento.get(nome)
            upd = atualizacoes.get(nome)
            if info and upd and info.get("automatico") is True:
                if not entrada[-1].endswith("\n"):
                    entrada[-1] += eol  # a linha final ganha fim de linha ao receber novas linhas
                    sem_eol_final = True
                else:
                    sem_eol_final = False
                nova = _editar_entrada(entrada, nome, upd, str(info["pin"]), branch_ambiente, eol)
                if nova is entrada and sem_eol_final:
                    nova = entrada[:-1] + [entrada[-1].rstrip("\r\n")]
                entrada = nova
            saida.extend(entrada)
            i = j
    return "".join(saida)
