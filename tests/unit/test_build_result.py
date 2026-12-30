"""Testes do módulo build_result (saídas simuladas de docker inspect e git)."""
import json

import pytest

from rerdeploy import build_result as br

OWNER = "rural-environmental-registry"
TAG = "0.0.5-dev"
SHA = "a" * 40


def _digest(i: int) -> str:
    return "sha256:" + f"{i:064x}"


def _executor(digests=None, shas=None):
    """Simula docker inspect e git rev-parse."""
    digests = digests if digests is not None else {
        s: f"{br.REGISTRY}/{OWNER}/{s}@{_digest(n)}" for n, s in enumerate(br.IMAGENS_DSP, 1)
    }

    def exe(cmd, cwd):
        if cmd[0] == "docker":
            servico = cmd[-1].rsplit("/", 1)[1].split(":")[0]
            if servico not in digests:
                raise br.BuildResultErro(f"sem imagem {servico}")
            return digests[servico] + "\n"
        return (shas or {}).get(cmd[2], SHA) + "\n"

    return exe


def _gerar(tmp_path, executor):
    saida = tmp_path / "build-result.json"
    args = dict(
        repositorio="Rural-Environmental-Registry/dsp-core",
        commit=SHA, branch="release/dev", run_id=1, versao="0.0.5",
        tag=TAG, owner=OWNER, saida=saida, executor=executor,
    )
    return saida, args


def test_gera_9_digests_e_4_shas(tmp_path):
    saida, args = _gerar(tmp_path, _executor())
    dados = br.gerar(**args)
    assert len(dados["imagens"]) == 9
    assert set(dados["irmaos"]) == set(br.IRMAOS_DSP)
    gravado = json.loads(saida.read_text(encoding="utf-8"))
    assert gravado == dados
    br.validar(gravado)
    assert not saida.read_bytes().startswith(b"\xef\xbb\xbf")


def test_digest_faltando_falha_e_nao_grava(tmp_path):
    digests = {s: f"{br.REGISTRY}/{OWNER}/{s}@{_digest(1)}" for s in br.IMAGENS_DSP}
    del digests["dsp-gateway"]
    saida, args = _gerar(tmp_path, _executor(digests))
    with pytest.raises(br.BuildResultErro):
        br.gerar(**args)
    assert not saida.exists()


def test_digest_vazio_falha(tmp_path):
    digests = {s: f"{br.REGISTRY}/{OWNER}/{s}@{_digest(1)}" for s in br.IMAGENS_DSP}
    digests["dsp-db"] = ""
    saida, args = _gerar(tmp_path, _executor(digests))
    with pytest.raises(br.BuildResultErro, match="vazio"):
        br.gerar(**args)
    assert not saida.exists()


def test_digest_mal_formado_falha(tmp_path):
    digests = {s: f"{br.REGISTRY}/{OWNER}/{s}@{_digest(1)}" for s in br.IMAGENS_DSP}
    digests["dsp-db"] = f"{br.REGISTRY}/{OWNER}/dsp-db@sha256:XYZ"
    saida, args = _gerar(tmp_path, _executor(digests))
    with pytest.raises(br.BuildResultErro, match="mal formado"):
        br.gerar(**args)
    assert not saida.exists()


def test_repodigest_de_outra_imagem_falha():
    with pytest.raises(br.BuildResultErro, match="outra imagem"):
        br.extrair_digest(f"ghcr.io/{OWNER}/dsp-db@{_digest(1)}", f"ghcr.io/{OWNER}/dsp-backend")


def test_sha_de_irmao_invalido_falha(tmp_path):
    saida, args = _gerar(tmp_path, _executor(shas={"../backend": "xyz"}))
    with pytest.raises(br.BuildResultErro, match="SHA"):
        br.gerar(**args)
    assert not saida.exists()


def test_validar_rejeita_digest_vazio():
    dados = br.montar(
        repositorio="r", commit=SHA, branch="b", run_id=1, versao="1", tag="1-dev",
        imagens=[{"servico": "s", "imagem": "i", "digest": _digest(1)}], irmaos={},
    )
    dados["imagens"][0]["digest"] = ""
    with pytest.raises(br.BuildResultErro):
        br.validar(dados)
