"""Check_Irmaos_DSP: avaliação pura e coleta com cliente falso."""
import json

from rerdeploy import irmaos_dsp


def _verde():
    return {
        "prs_abertos": [],
        "branch_existe": True,
        "checks": [{"nome": "build", "status": "completed", "conclusao": "success"}],
    }


def _estados(**alteracoes):
    estados = {r: _verde() for r in irmaos_dsp.IRMAOS}
    estados.update(alteracoes)
    return estados


def test_todos_verdes_aprova():
    r = irmaos_dsp.avaliar(_estados())
    assert r["aprovado"] is True
    assert r["pendentes"] == []


def test_pr_aberto_reprova_e_cita_o_irmao():
    e = _verde()
    e["prs_abertos"] = [7]
    r = irmaos_dsp.avaliar(_estados(**{"dsp-frontend": e}))
    assert not r["aprovado"]
    assert [p["repositorio"] for p in r["pendentes"]] == ["dsp-frontend"]
    assert "#7" in r["motivo"] and "dsp-frontend" in r["motivo"]


def test_branch_ausente_reprova():
    r = irmaos_dsp.avaliar(_estados(**{"dsp-backend": {"prs_abertos": [], "branch_existe": False, "checks": []}}))
    assert not r["aprovado"]
    assert "release/dev" in r["motivo"]


def test_check_pendente_reprova():
    e = _verde()
    e["checks"].append({"nome": "codeql", "status": "in_progress", "conclusao": None})
    r = irmaos_dsp.avaliar(_estados(**{"dsp-job-data-migration": e}))
    assert not r["aprovado"]
    assert "pendente" in r["motivo"] and "codeql" in r["motivo"]


def test_check_com_falha_reprova():
    e = _verde()
    e["checks"][0]["conclusao"] = "failure"
    r = irmaos_dsp.avaliar(_estados(**{"dsp-job-geo-file-generation": e}))
    assert not r["aprovado"]
    assert "falha" in r["motivo"]


def test_irmao_sem_check_conta_como_verde():
    r = irmaos_dsp.avaliar(_estados(**{"dsp-backend": {"prs_abertos": [], "branch_existe": True, "checks": []}}))
    assert r["aprovado"]


def test_mensagem_contem_cada_pendente():
    ruim = {"prs_abertos": [1], "branch_existe": True, "checks": []}
    r = irmaos_dsp.avaliar(_estados(**{"dsp-backend": ruim, "dsp-frontend": dict(ruim)}))
    assert {p["repositorio"] for p in r["pendentes"]} == {"dsp-backend", "dsp-frontend"}
    assert "dsp-backend" in r["motivo"] and "dsp-frontend" in r["motivo"]


def _cliente_falso(sem_branch=(), pr_aberto=()):
    chamadas = []

    def cliente(caminho):
        chamadas.append(caminho)
        repo = caminho.split("/")[3]
        if "/pulls?" in caminho:
            return [{"number": 5}] if repo in pr_aberto else []
        if "/branches/" in caminho:
            if repo in sem_branch:
                raise irmaos_dsp.ErroApi(404, caminho)
            return {"commit": {"sha": "a" * 40}}
        if caminho.endswith("/status?per_page=100"):
            return {"statuses": [{"context": "ci/legado", "state": "pending"}]} if repo == "dsp-frontend" else {"statuses": []}
        if "/check-runs" in caminho:
            return {"check_runs": [{"name": "build", "status": "completed", "conclusion": "success"}]}
        raise AssertionError(caminho)

    cliente.chamadas = chamadas
    return cliente


def test_coletar_usa_so_get_da_api_e_converte_estado():
    cliente = _cliente_falso(sem_branch=("dsp-backend",), pr_aberto=("dsp-job-data-migration",))
    estados = irmaos_dsp.coletar(cliente)
    assert set(estados) == set(irmaos_dsp.IRMAOS)
    assert estados["dsp-backend"]["branch_existe"] is False
    assert estados["dsp-job-data-migration"]["prs_abertos"] == [5]
    assert estados["dsp-frontend"]["checks"][-1] == {"nome": "ci/legado", "status": "in_progress", "conclusao": None}
    assert any("base=release%2Fdev&head=Rural-Environmental-Registry%3Adevelop" in c for c in cliente.chamadas)
    r = irmaos_dsp.avaliar(estados)
    assert {p["repositorio"] for p in r["pendentes"]} == {"dsp-backend", "dsp-job-data-migration", "dsp-frontend"}


def test_main_grava_saidas_e_retorna_1_se_reprovado(tmp_path, monkeypatch):
    saida, resumo = tmp_path / "out", tmp_path / "sum"
    monkeypatch.setenv("GITHUB_OUTPUT", str(saida))
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(resumo))
    assert irmaos_dsp.main(_cliente_falso(pr_aberto=("dsp-backend",))) == 1
    linhas = dict(l.split("=", 1) for l in saida.read_text(encoding="utf-8").splitlines())
    assert linhas["aprovado"] == "false"
    assert json.loads(linhas["pendentes"])[0]["repositorio"] == "dsp-backend"
    assert "dsp-backend" in linhas["motivo"]
    assert "dsp-backend" in resumo.read_text(encoding="utf-8")


def test_main_falha_fechada_se_api_indisponivel(tmp_path, monkeypatch):
    saida = tmp_path / "out"
    monkeypatch.setenv("GITHUB_OUTPUT", str(saida))
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)

    def quebrado(caminho):
        raise irmaos_dsp.ErroApi(500, caminho)

    assert irmaos_dsp.main(quebrado) == 1
    assert "aprovado=false" in saida.read_text(encoding="utf-8")
