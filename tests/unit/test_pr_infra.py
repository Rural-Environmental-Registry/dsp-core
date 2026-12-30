import pytest

from rerdeploy import pr_infra

D1, D2 = "sha256:" + "a" * 64, "sha256:" + "b" * 64
IRMAOS = {r: "c" * 40 for r in pr_infra.IRMAOS_DSP}


def _contrato(servicos=("dsp-backend",), produto="dsp"):
    return {
        "produto": produto,
        "ambiente": "dev",
        "imagens": [
            {"servico": s, "imagem": f"ghcr.io/exemplo-org/{s}", "tag": "0.0.5-dev", "digest": D1}
            for s in servicos
        ],
        "commit_origem": "d" * 40,
        "repositorio_origem": "exemplo-org/dsp-core",
        "run_id": 42,
    }


def test_branch_e_titulo():
    c = _contrato()
    assert pr_infra.nome_branch("dsp", "dev", c["imagens"]) == "chore/dsp-dev-dsp-backend"
    assert pr_infra.titulo("dsp", "dev", c["imagens"]) == "chore(dsp-dev): dsp-backend 0.0.5-dev"


def test_branch_varios_servicos_ordenados_e_lote():
    c = _contrato(("dsp-gateway", "dsp-backend"))
    assert pr_infra.nome_branch("dsp", "dev", c["imagens"]) == "chore/dsp-dev-dsp-backend-dsp-gateway"
    c = _contrato(("a", "b", "c", "d"))
    assert pr_infra.nome_branch("dsp", "dev", c["imagens"]) == "chore/dsp-dev-lote-0.0.5-dev"


def test_corpo_tem_digests_e_irmaos():
    texto = pr_infra.corpo(_contrato(), {"dsp-backend": D2}, IRMAOS)
    assert D1 in texto and D2 in texto
    assert all(sha in texto for sha in IRMAOS.values())
    assert texto == pr_infra.corpo(_contrato(), {"dsp-backend": D2}, IRMAOS)


def test_corpo_dsp_exige_irmaos_e_rer_nao():
    with pytest.raises(ValueError):
        pr_infra.corpo(_contrato(), {"dsp-backend": D2})
    assert "SHAs dos irmãos" not in pr_infra.corpo(_contrato(produto="rer"), {})


def test_planejar():
    b = "chore/dsp-dev-dsp-backend"
    assert pr_infra.planejar(b, [], False) == "criar"
    assert pr_infra.planejar(b, ["outra", b], False) == "atualizar"
    assert pr_infra.planejar(b, [{"headRefName": b}], False) == "atualizar"
    assert pr_infra.planejar(b, [b], True) == "nada"

def test_irmaos_dsp_sao_os_4_corretos_e_aparecem_no_corpo():
    assert pr_infra.IRMAOS_DSP == (
        "dsp-backend",
        "dsp-frontend",
        "dsp-job-data-migration",
        "dsp-job-geo-file-generation",
    )
    shas = {r: f"{i}" * 40 for i, r in enumerate(pr_infra.IRMAOS_DSP)}
    texto = pr_infra.corpo(_contrato(), {}, shas)
    for repo, sha in shas.items():
        assert f"- {repo}: {sha}" in texto
    assert "dsp-gateway:" not in texto and "dsp-geoserver:" not in texto
