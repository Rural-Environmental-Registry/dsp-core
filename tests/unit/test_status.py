"""Testes do módulo status (agregação, veredito e Relatorio_Execucao com dados sintéticos)."""
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from rerdeploy import status as st

SCHEMA = json.loads(
    (
        Path(__file__).resolve().parents[2]
        / "scripts" / "rerdeploy" / "schema" / "relatorio-execucao.schema.json"
    ).read_text(encoding="utf-8")
)
NOMES = ("PR", "MERGE", "BUILD", "MANIFESTO", "SYNC", "VERIFICACAO")
INICIO = datetime(2026, 12, 22, 15, 30, tzinfo=timezone(timedelta(hours=-3)))
FIM = INICIO + timedelta(minutes=22)


def _etapas(*status, fonte="run 1"):
    return [st.Etapa(n, s, fonte=fonte) for n, s in zip(NOMES, status)]


def _relatorio(etapas, **kw):
    base = dict(
        produto="dsp", ambiente="dev", inicio=INICIO, fim=FIM, etapas=etapas,
        repositorios=[{"nome": "dsp-core", "branch": "develop", "head": "d4ce0ce"}],
        pr_promocao=12, pr_infra=34, run_id=56, sha_merge="a" * 40,
        links=["https://github.com/org/repo/pull/12"],
    )
    base.update(kw)
    return st.montar_relatorio(**base)


def test_agregar_apos_falha_as_seguintes_ficam_nao_verificado():
    r = st.agregar(_etapas("SUCESSO", "SUCESSO", "FALHA", "SUCESSO", "FALHA", "SUCESSO"))
    assert [e.status for e in r] == [
        "SUCESSO", "SUCESSO", "FALHA", "NAO_VERIFICADO", "NAO_VERIFICADO", "NAO_VERIFICADO",
    ]


def test_etapa_sem_fonte_nao_vira_sucesso():
    etapas = [st.Etapa("PR", "SUCESSO", fonte=""), st.Etapa("MERGE", "SUCESSO", fonte="  ")]
    r = st.agregar(etapas)
    assert [e.status for e in r] == ["NAO_VERIFICADO", "NAO_VERIFICADO"]
    assert st.veredito(r) == "NAO_VERIFICADO"


def test_agregar_nao_altera_entrada_e_ignora_produto():
    entrada = _etapas("SUCESSO", "FALHA", "SUCESSO")
    assert st.agregar(entrada) == st.agregar(list(entrada))
    assert entrada[2].status == "SUCESSO"


def test_status_invalido_e_recusado():
    with pytest.raises(ValueError):
        st.Etapa("PR", "OK")


def test_veredito():
    assert st.veredito(_etapas(*["SUCESSO"] * 6)) == "SUCESSO"
    assert st.veredito(_etapas("SUCESSO", "FALHA")) == "FALHA"
    assert st.veredito(_etapas("SUCESSO", "NAO_VERIFICADO")) == "NAO_VERIFICADO"
    assert st.veredito([]) == "NAO_VERIFICADO"


def test_kiro_nao_executou_marca_sync_e_verificacao():
    r = st.marcar_pendentes_kiro(_etapas(*["SUCESSO"] * 6), kiro_executou=False)
    assert [e.status for e in r] == ["SUCESSO"] * 4 + ["NAO_VERIFICADO"] * 2
    assert st.marcar_pendentes_kiro(_etapas(*["SUCESSO"] * 6), kiro_executou=True)[5].status == "SUCESSO"


def test_relatorio_valida_no_schema_e_campos():
    etapas = _etapas(*["SUCESSO"] * 4) + [
        st.Etapa("SYNC", "NAO_VERIFICADO", detalhe="túnel inativo"),
        st.Etapa("VERIFICACAO", "SUCESSO", fonte="kubectl"),
    ]
    rel = _relatorio(
        etapas, divergencias_abertas=["dsp-gateway-quebrada"],
        pre_condicoes=[{"nome": "overlay_valido", "ok": True}],
        risco_merge_workflow=True, pendencias=["renovar credencial"],
    )
    Draft202012Validator(SCHEMA).validate(json.loads(st.serializar(rel)))
    assert rel["status_final"] == "NAO_VERIFICADO"
    assert rel["identificadores"] == {
        "pr_promocao": 12, "pr_infra": 34, "run_id": 56, "sha_merge": "a" * 40,
    }
    assert rel["execucao_id"] == "2026-12-22T1530-dsp-dev-001"
    assert rel["divergencias_abertas"] == ["dsp-gateway-quebrada"]
    assert rel["riscos_aceitos"] == [st.RISCO_MERGE_WORKFLOW]
    assert rel["etapas"][4]["agente"] == "kiro"


def test_relatorio_sem_risco_e_sem_kiro_valida():
    rel = _relatorio(_etapas(*["SUCESSO"] * 6), kiro_executou=False)
    Draft202012Validator(SCHEMA).validate(json.loads(st.serializar(rel)))
    assert rel["riscos_aceitos"] == []
    assert rel["status_final"] == "NAO_VERIFICADO"


def test_serializar_sanitiza_segredos_e_ips():
    token = "ghp_" + "A" * 30
    etapas = [st.Etapa("PR", "FALHA", fonte="run", detalhe=f"erro {token} em 10.20.30.40")]
    rel = _relatorio(etapas, pendencias=["ver 10.1.2.3"])
    saida = st.serializar(rel)
    assert token not in saida and "10.20.30.40" not in saida and "10.1.2.3" not in saida
    assert "[REDIGIDO:token]" in saida and "[REDIGIDO:ip]" in saida


def test_nome_arquivo_tem_data_hora_produto_ambiente():
    rel = _relatorio(_etapas("SUCESSO"))
    assert st.nome_arquivo(rel) == "relatorio-2026-12-22_153000-dsp-dev.json"


def test_nome_arquivo_recusa_ambiente_com_caminho():
    rel = _relatorio(_etapas("SUCESSO"))
    rel["ambiente"] = "../x"
    with pytest.raises(ValueError):
        st.nome_arquivo(rel)


def test_serializar_e_deterministico():
    etapas = _etapas("SUCESSO", "FALHA", "SUCESSO")
    assert st.serializar(_relatorio(etapas)) == st.serializar(_relatorio(list(etapas)))
