"""Verificacao_Promocao: regras R1 a R9, resumo, coleta com cliente falso e ações."""
import json
from dataclasses import replace
from pathlib import Path

import pytest

from rerdeploy import promocao as p
from rerdeploy.retry import RespostaHttp

REPO = "Rural-Environmental-Registry/dsp-backend"
DSP_CORE = p.REPOSITORIO_DSP_CORE
APP = "automacao-rer[bot]"
SHA = "a" * 40
MANIFESTO = {
    "versao_esquema": 1,
    "ambientes": {
        "dev": {"habilitado": True, "aprovacao_automatica": True, "espera_checks_min": 30},
        "qa": {"habilitado": False},
    },
}


def _commit(sha="1" * 40, merge=False, prs=None):
    if prs is None:
        prs = (p.PrAssociado(3, "dtp-user", "develop", True),)
    return p.Commit(sha, merge, tuple(prs))


def _entrada(**alteracoes):
    base = dict(
        repositorio=REPO,
        ambiente="dev",
        numero=7,
        autor="DTP-User",
        base="release/dev",
        head_ref="develop",
        base_repositorio=REPO,
        head_repositorio=REPO,
        head_sha=SHA,
        mergeable=True,
        commits=(_commit(), _commit("2" * 40, merge=True, prs=())),
        arquivos=("src/App.java",),
        checks=(p.Check("build", "completed", "success"),),
        commits_ausentes_em_develop=(p.CommitAusente("9" * 40, True),),
        version_base="0.0.3",
        version_head="0.0.4",
        autorizados=frozenset({"dtp-user", "dtp-dois"}),
        manifesto=MANIFESTO,
        login_app=APP,
    )
    base.update(alteracoes)
    return p.EntradaPromocao(**base)


def _falhas(entrada):
    return {r.id for r in p.avaliar(entrada).falhas}


def test_estado_verde_aprova():
    r = p.avaliar(_entrada())
    assert r.aprovar is True
    assert r.falhas == ()
    assert r.regra("R6").estado == p.NAO_SE_APLICA


# ---- R1 ----------------------------------------------------------------


def test_r1_commit_sem_pr_reprova():
    assert _falhas(_entrada(commits=(_commit(prs=()),))) == {"R1"}


def test_r1_pr_nao_mesclado_ou_de_outra_base_nao_conta():
    prs = (p.PrAssociado(3, "dtp-user", "develop", False), p.PrAssociado(4, "dtp-user", "release/dev", True))
    assert _falhas(_entrada(commits=(_commit(prs=prs),))) == {"R1"}


def test_r1_autor_fora_do_time_exige_review_de_outra_pessoa():
    sem = p.PrAssociado(3, "fabrica", "develop", True, ())
    assert "R1" in _falhas(_entrada(commits=(_commit(prs=(sem,)),)))
    com = p.PrAssociado(3, "fabrica", "develop", True, ("dtp-dois",))
    assert "R1" not in _falhas(_entrada(commits=(_commit(prs=(com,)),)))


def test_r1_review_do_proprio_autor_ou_do_app_nao_vale():
    proprio = p.PrAssociado(3, "fabrica", "develop", True, ("Fabrica",))
    assert "R1" in _falhas(_entrada(commits=(_commit(prs=(proprio,)),)))
    app = p.PrAssociado(3, "fabrica", "develop", True, (APP,))
    assert "R1" in _falhas(_entrada(commits=(_commit(prs=(app,)),)))


def test_r1_nada_a_promover_e_commits_truncados_reprovam():
    assert "R1" in _falhas(_entrada(commits=()))
    assert "R1" in _falhas(_entrada(commits_truncados=True))


def test_r1_merge_commits_sao_ignorados():
    e = _entrada(commits=(_commit("3" * 40, merge=True, prs=()),))
    assert "R1" not in _falhas(e)


# ---- R2 ----------------------------------------------------------------


@pytest.mark.parametrize(
    "check",
    [p.Check("lint", "completed", "failure"), p.Check("lint", "in_progress"), p.Check("lint", "queued")],
)
def test_r2_falha_ou_pendente_reprova(check):
    e = _entrada(checks=(p.Check("build", "completed", "success"), check))
    assert _falhas(e) == {"R2"}


def test_r2_neutro_pulado_e_sem_check_sao_verdes():
    e = _entrada(checks=(p.Check("a", "completed", "neutral"), p.Check("b", "completed", "skipped")))
    assert p.avaliar(e).aprovar
    assert p.avaliar(_entrada(checks=())).aprovar


def test_r2_motivo_diz_pendente():
    r = p.avaliar(_entrada(checks=(p.Check("docker-build", "in_progress"),)))
    assert "pendente: docker-build" in r.regra("R2").motivo


# ---- R3 ----------------------------------------------------------------


@pytest.mark.parametrize("mergeable", [False, None])
def test_r3_conflito_ou_indeterminado_reprova(mergeable):
    assert _falhas(_entrada(mergeable=mergeable)) == {"R3"}


def test_r3_commit_proprio_em_release_reprova_e_so_merge_passa():
    assert _falhas(_entrada(commits_ausentes_em_develop=(p.CommitAusente("8" * 40, False),))) == {"R3"}
    assert "R3" not in _falhas(_entrada(commits_ausentes_em_develop=()))


# ---- R4 ----------------------------------------------------------------


def test_r4_sem_version_nas_duas_nao_se_aplica():
    r = p.avaliar(_entrada(version_base=None, version_head=None))
    assert r.aprovar
    assert r.regra("R4").estado == p.NAO_SE_APLICA


def test_r4_version_em_um_lado_so_ou_igual_reprova():
    assert _falhas(_entrada(version_base=None)) == {"R4"}
    assert _falhas(_entrada(version_head=None)) == {"R4"}
    assert _falhas(_entrada(version_head="0.0.3\n")) == {"R4"}


# ---- R5, R6, R7, R8, R9 -----------------------------------------------


def test_r5_workflow_alterado_reprova_mesmo_renomeado():
    assert _falhas(_entrada(arquivos=(".github/workflows/x.yml",))) == {"R5"}
    assert _falhas(_entrada(arquivos=("a.yml", ".github/workflows/antigo.yml"))) == {"R5"}


def test_r6_so_no_dsp_core():
    verde = p.Irmaos(True, (), "ok")
    assert p.avaliar(_entrada(repositorio=DSP_CORE, base_repositorio=DSP_CORE, head_repositorio=DSP_CORE, irmaos=verde)).aprovar
    pendente = p.Irmaos(False, (("dsp-backend", "PR aberto"),), "dsp-backend: PR aberto")
    e = _entrada(repositorio=DSP_CORE, base_repositorio=DSP_CORE, head_repositorio=DSP_CORE, irmaos=pendente)
    assert _falhas(e) == {"R6"}
    e2 = replace(e, irmaos=None)
    assert _falhas(e2) == {"R6"}
    # Fora do dsp-core o resultado dos irmãos é ignorado.
    assert p.avaliar(_entrada(irmaos=pendente)).aprovar


def test_r7_autor_fora_do_time_nunca_aprova():
    assert "R7" in _falhas(_entrada(autor="fabrica"))
    assert p.avaliar(_entrada(autor="dtp-dois")).aprovar  # sem diferenciar maiúsculas


def test_r7_lista_indisponivel_reprova():
    assert "R7" in _falhas(_entrada(autorizados=frozenset(), autorizados_disponiveis=False))


def test_r8_agente_bloqueou_reprova():
    assert _falhas(_entrada(agente_bloqueou=True)) == {"R8"}


def test_r9_ambiente_sem_aprovacao_automatica_ou_desabilitado():
    desligado = {"versao_esquema": 1, "ambientes": {"dev": {"habilitado": True, "aprovacao_automatica": False}}}
    assert _falhas(_entrada(manifesto=desligado)) == {"R9"}
    assert "R9" in _falhas(_entrada(ambiente="qa", base="release/qa"))
    assert "R9" in _falhas(_entrada(ambiente="prd", base="release/prd"))


# ---- escopo e autoria --------------------------------------------------


@pytest.mark.parametrize(
    "alteracao",
    [
        {"base": "main"},
        {"head_ref": "feature/x"},
        {"head_repositorio": "fork/dsp-backend"},
    ],
)
def test_escopo_base_e_head_errados_reprovam(alteracao):
    assert "ESCOPO" in _falhas(_entrada(**alteracao))


def test_pr_de_autoria_do_app_nunca_aprova():
    e = _entrada(autor=APP, autorizados=frozenset({APP.lower()}))
    r = p.avaliar(e)
    assert not r.aprovar
    assert "AUTORIA_APP" in {x.id for x in r.falhas}


# ---- resumo ------------------------------------------------------------


def test_resumo_e_deterministico_e_tem_marcador_na_primeira_linha():
    e = _entrada()
    r = p.avaliar(e)
    a, b = p.resumo(e, r), p.resumo(e, r)
    assert a == b
    assert a.splitlines()[0] == p.MARCADOR


def test_resumo_tem_commits_version_arquivos_e_regras():
    e = _entrada(arquivos=("a.txt", "b/c.txt"))
    texto = p.resumo(e, p.avaliar(e))
    for esperado in ("`1111111`", "`2222222` (merge)", "`0.0.3`", "`0.0.4`", "`a.txt`", "`b/c.txt`", "R1:", "R9:", "dsp-backend", "dev"):
        assert esperado in texto
    assert "aprovação automática liberada" in texto


def test_resumo_nada_a_promover_e_pr_duplicado():
    e = _entrada(commits=(), prs_duplicados=(12, 15), version_base=None, version_head=None)
    texto = p.resumo(e, p.avaliar(e))
    assert "Nada a promover" in texto
    assert "#12, #15" in texto
    assert "Não se aplica" in texto


def test_resumo_dsp_core_lista_irmaos_pendentes():
    irmaos = p.Irmaos(False, (("dsp-frontend", "check com falha: build"),), "x")
    e = _entrada(repositorio=DSP_CORE, base_repositorio=DSP_CORE, head_repositorio=DSP_CORE, irmaos=irmaos)
    texto = p.resumo(e, p.avaliar(e))
    assert "**dsp-frontend**: check com falha: build" in texto
    assert "sem aprovação automática" in texto


def test_resumo_sanitiza_segredo_host_e_mencao():
    token = "ghp_" + "A" * 30
    irmaos = p.Irmaos(False, (("dsp-backend", f"falha em db.interno.svc ip 10.1.2.3 {token} @alguem"),), "")
    e = _entrada(repositorio=DSP_CORE, base_repositorio=DSP_CORE, head_repositorio=DSP_CORE, irmaos=irmaos)
    texto = p.resumo(e, p.avaliar(e), sufixos_host=("svc",))
    assert token not in texto
    assert "10.1.2.3" not in texto
    assert "db.interno.svc" not in texto
    assert "@alguem" not in texto


def test_resumo_corta_listas_so_se_passar_do_limite():
    muitos = tuple(f"dir/arquivo-{i:05d}-" + "x" * 60 + ".txt" for i in range(1200))
    e = _entrada(arquivos=muitos)
    texto = p.resumo(e, p.avaliar(e))
    assert len(texto) <= p.LIMITE_COMENTARIO + 2000
    assert "e mais" in texto


# ---- espera de checks --------------------------------------------------


def test_aguardar_checks_espera_ate_concluir():
    estados = iter(
        [(p.Check("a", "in_progress"),), (p.Check("a", "in_progress"),), (p.Check("a", "completed", "success"),)]
    )
    dormidas = []
    saida = p.aguardar_checks(lambda: next(estados), 30, dormidas.append, 30)
    assert saida[0].status == "completed"
    assert dormidas == [30, 30]


def test_aguardar_checks_vence_o_prazo_e_devolve_pendente():
    dormidas = []
    saida = p.aguardar_checks(lambda: (p.Check("a", "queued"),), 2, dormidas.append, 30)
    assert saida[0].status == "queued"
    assert sum(dormidas) == 120


def test_aguardar_checks_sem_espera_nao_dorme():
    dormidas = []
    p.aguardar_checks(lambda: (p.Check("a", "queued"),), 0, dormidas.append, 30)
    assert dormidas == []


# ---- cliente falso -----------------------------------------------------


class FalsoGithub:
    """Leitura por caminho (sem a query, a menos que haja chave exata) e escrita registrada."""

    def __init__(self, respostas, status_escrita=200):
        self.respostas = dict(respostas)
        self.status_escrita = status_escrita
        self.gets = []
        self.escritas = []

    def get(self, caminho, aceitar=None):
        self.gets.append(caminho)
        for chave in (caminho, caminho.split("?")[0]):
            if chave in self.respostas:
                return RespostaHttp(200, {}, self.respostas[chave])
        return RespostaHttp(404, {}, None)

    def enviar(self, metodo, caminho, corpo=None):
        self.escritas.append((metodo, caminho, corpo))
        return RespostaHttp(self.status_escrita, {}, {})


class SoLeitura:
    """Prova que a coleta só usa GET: não tem ``enviar``."""

    def __init__(self, falso):
        self._falso = falso

    def get(self, caminho, aceitar=None):
        return self._falso.get(caminho, aceitar)


def _api_basica(**extras):
    r = f"/repos/{REPO}"
    api = {
        f"{r}/pulls/7": {
            "user": {"login": "DTP-User"},
            "base": {"ref": "release/dev", "repo": {"full_name": REPO}},
            "head": {"ref": "develop", "sha": SHA, "repo": {"full_name": REPO}},
            "mergeable": True,
        },
        f"{r}/pulls/7/commits": [
            {"sha": "1" * 40, "parents": [{}]},
            {"sha": "2" * 40, "parents": [{}, {}]},
        ],
        f"{r}/commits/{'1' * 40}/pulls": [
            {"number": 3, "user": {"login": "fabrica"}, "base": {"ref": "develop"}, "merged_at": "2026-12-01T00:00:00Z"},
            {"number": 7, "user": {"login": "DTP-User"}, "base": {"ref": "release/dev"}, "merged_at": None},
        ],
        f"{r}/pulls/3/reviews": [
            {"user": {"login": "dtp-dois"}, "state": "COMMENTED"},
            {"user": {"login": "dtp-dois"}, "state": "APPROVED"},
        ],
        f"{r}/pulls/7/files": [{"filename": "src/A.java"}, {"filename": "b.yml", "previous_filename": "a.yml"}],
        f"{r}/commits/{SHA}/check-runs": {
            "check_runs": [
                {"name": "build", "status": "completed", "conclusion": "success", "details_url": "https://github.com/o/r/actions/runs/55/job/1"},
                {"name": "proprio", "status": "in_progress", "conclusion": None, "details_url": "https://github.com/o/r/actions/runs/99/job/2"},
            ]
        },
        f"{r}/commits/{SHA}/status": {"statuses": [{"context": "ci/legado", "state": "success"}]},
        f"{r}/compare/develop...release/dev": {"ahead_by": 1, "commits": [{"sha": "9" * 40, "parents": [{}, {}]}]},
        f"{r}/contents/VERSION?ref=release%2Fdev": "0.0.3\n",
        f"{r}/contents/VERSION?ref={SHA}": "0.0.4\n",
        f"{r}/pulls": [{"number": 7}, {"number": 8}],
        f"{r}/pulls/7/reviews": [
            {"id": 100, "user": {"login": APP}, "state": "APPROVED", "commit_id": "old"},
            {"id": 101, "user": {"login": "outro"}, "state": "APPROVED", "commit_id": SHA},
        ],
    }
    api.update(extras)
    return api


def _config(**alteracoes):
    base = dict(repositorio=REPO, numero=7, ambiente="dev", login_app=APP, run_id="99")
    base.update(alteracoes)
    return p.Config(**base)


def test_montar_entrada_coleta_tudo_so_com_get():
    leitura = SoLeitura(FalsoGithub(_api_basica()))
    dormidas = []
    e = p.montar_entrada(_config(), leitura, MANIFESTO, frozenset({"dtp-user"}), True, None, dormidas.append)
    assert e.autor == "DTP-User" and e.head_sha == SHA and e.mergeable is True
    assert [c.merge for c in e.commits] == [False, True]
    assert e.commits[0].prs[0] == p.PrAssociado(3, "fabrica", "develop", True, ("dtp-dois",))
    assert e.arquivos == ("a.yml", "b.yml", "src/A.java")
    assert {c.nome for c in e.checks} == {"build", "ci/legado"}  # o check da própria execução (run 99) fica de fora
    assert e.commits_ausentes_em_develop == (p.CommitAusente("9" * 40, True),)
    assert (e.version_base, e.version_head) == ("0.0.3", "0.0.4")
    assert e.prs_duplicados == (8,)
    assert e.reviews_app == (p.ReviewApp(100, "old"),)
    assert p.avaliar(e).aprovar is True  # DTP-User bate com dtp-user sem diferenciar maiúsculas


def test_coletar_pr_repete_enquanto_mergeable_for_nulo():
    api = _api_basica()
    api[f"/repos/{REPO}/pulls/7"] = dict(api[f"/repos/{REPO}/pulls/7"], mergeable=None)
    dormidas = []
    pr = p.coletar_pr(SoLeitura(FalsoGithub(api)), REPO, 7, dormidas.append)
    assert pr["mergeable"] is None
    assert len(dormidas) == 5


def test_coleta_com_5xx_usa_retry_e_depois_reprova_fechado():
    class Instavel:
        def __init__(self):
            self.n = 0

        def get(self, caminho, aceitar=None):
            self.n += 1
            return RespostaHttp(503, {}, None)

    dormidas = []
    with pytest.raises(p.ErroApi):
        p.coletar_pr(Instavel(), REPO, 7, dormidas.append)
    assert dormidas == [5, 15, 45]


def test_coletar_version_ausente_devolve_none():
    assert p.coletar_version(FalsoGithub({}), REPO, "release/dev", lambda s: None) is None


def test_coletar_ausentes_marca_lista_truncada():
    api = {f"/repos/{REPO}/compare/develop...release/dev": {"ahead_by": 400, "commits": [{"sha": "a" * 40, "parents": [{}, {}]}]}}
    ausentes = p.coletar_ausentes_em_develop(FalsoGithub(api), REPO, "release/dev", lambda s: None)
    assert any(not c.merge for c in ausentes)


def test_coletar_estado_irmaos_falha_fechada_sem_api():
    irmaos = p.coletar_estado_irmaos(FalsoGithub({}), lambda s: None)
    assert irmaos.aprovado is False
    assert "Não foi possível" in irmaos.motivo


# ---- Irmãos e manifesto ------------------------------------------------


def test_irmaos_do_ambiente():
    assert p.irmaos_do_ambiente({}, REPO) is None
    ok = p.irmaos_do_ambiente({"IRMAOS_APROVADO": "true"}, DSP_CORE)
    assert ok.aprovado is True
    pend = json.dumps([{"repositorio": "dsp-backend", "motivo": "PR aberto"}])
    ruim = p.irmaos_do_ambiente({"IRMAOS_APROVADO": "false", "IRMAOS_PENDENTES": pend, "IRMAOS_MOTIVO": "x"}, DSP_CORE)
    assert ruim.aprovado is False and ruim.pendentes == (("dsp-backend", "PR aberto"),)
    assert p.irmaos_do_ambiente({}, DSP_CORE).aprovado is False  # sem resultado: falha fechada
    assert p.irmaos_do_ambiente({"IRMAOS_APROVADO": "true", "IRMAOS_PENDENTES": "{"}, DSP_CORE).aprovado is False


def test_manifesto_real_e_valido_e_dev_aprova_automaticamente():
    m = p.carregar_manifesto()
    assert m["ambientes"]["dev"]["aprovacao_automatica"] is True
    assert m["ambientes"]["dev"]["espera_checks_min"] == 30
    assert m["ambientes"]["qa"]["habilitado"] is False
    assert p.espera_checks_min(m, "dev") == 30
    assert p.espera_checks_min({}, "dev") == p.ESPERA_CHECKS_MIN_PADRAO


def test_manifesto_invalido_e_rejeitado(tmp_path):
    ruim = tmp_path / "m.yaml"
    ruim.write_text("versao_esquema: 1\nambientes:\n  dev:\n    habilitado: sim\n", encoding="utf-8")
    with pytest.raises(p.ErroManifesto):
        p.carregar_manifesto(ruim)
    with pytest.raises(p.ErroManifesto):
        p.carregar_manifesto(tmp_path / "nao-existe.yaml")


def test_config_de_ambiente():
    env = {"GITHUB_REPOSITORY": REPO, "PR_NUMBER": "7", "AMBIENTE": "dev", "SUFIXOS_HOST_INTERNOS": "corp.exemplo, intra"}
    c = p.Config.de_ambiente(env)
    assert c.numero == 7 and "corp.exemplo" in c.sufixos_host and "svc" in c.sufixos_host
    with pytest.raises(ValueError):
        p.Config.de_ambiente({**env, "PR_NUMBER": "abc"})
    with pytest.raises(ValueError):
        p.Config.de_ambiente({"AMBIENTE": "dev"})


# ---- ações -------------------------------------------------------------


def _decisao(**alteracoes):
    base = dict(
        repositorio=REPO,
        numero=7,
        ambiente="dev",
        head_sha=SHA,
        base="release/dev",
        head_ref="develop",
        autor="dtp-user",
        login_app=APP,
        aprovar=True,
        descartar=False,
    )
    base.update(alteracoes)
    return p.Decisao(**base)


def _atual(**alteracoes):
    base = dict(
        autor="dtp-user",
        base="release/dev",
        base_repositorio=REPO,
        head_ref="develop",
        head_repositorio=REPO,
        head_sha=SHA,
        mergeable=True,
    )
    base.update(alteracoes)
    return base


def test_decidir_descarta_review_velha_ou_quando_nao_aprova_mais():
    e = _entrada(reviews_app=(p.ReviewApp(1, "velho"),))
    assert p.decidir(e, p.avaliar(e)).descartar is True
    atual = _entrada(reviews_app=(p.ReviewApp(1, SHA),))
    assert p.decidir(atual, p.avaliar(atual)).descartar is False
    reprovado = _entrada(autor="fabrica", reviews_app=(p.ReviewApp(1, SHA),))
    assert p.decidir(reprovado, p.avaliar(reprovado)).descartar is True
    assert p.decidir(_entrada(), p.avaliar(_entrada())).descartar is False


def test_aprovar_e_mesclar_quando_decisao_permite():
    api = FalsoGithub({f"/repos/{REPO}/pulls/7/reviews": []})
    assert p.aprovar_pr(api, api, _decisao(), _atual(), lambda s: None) == "aprovado"
    assert p.mesclar_pr(api, _decisao(), _atual(), lambda s: None) == "mesclado"
    (m1, c1, corpo1), (m2, c2, corpo2) = api.escritas
    assert (m1, c1) == ("POST", f"/repos/{REPO}/pulls/7/reviews")
    assert corpo1["event"] == "APPROVE" and corpo1["commit_id"] == SHA
    assert (m2, c2) == ("PUT", f"/repos/{REPO}/pulls/7/merge")
    assert corpo2 == {"merge_method": "merge", "sha": SHA}


def test_aprovar_nao_repete_review_do_app_no_mesmo_head():
    api = FalsoGithub({f"/repos/{REPO}/pulls/7/reviews": [{"id": 5, "user": {"login": APP}, "state": "APPROVED", "commit_id": SHA}]})
    assert p.aprovar_pr(api, api, _decisao(), _atual(), lambda s: None) == "já aprovado"
    assert api.escritas == []


@pytest.mark.parametrize(
    "decisao,atual",
    [
        ({"aprovar": False}, {}),
        ({}, {"head_sha": "b" * 40}),
        ({}, {"base": "main"}),
        ({}, {"head_ref": "feature/x"}),
        ({}, {"head_repositorio": "fork/x"}),
        ({"autor": APP}, {}),
        ({}, {"autor": APP}),
    ],
)
def test_acoes_recusadas_nao_escrevem(decisao, atual):
    api = FalsoGithub({f"/repos/{REPO}/pulls/7/reviews": []})
    with pytest.raises(p.ErroAcao):
        p.aprovar_pr(api, api, _decisao(**decisao), _atual(**atual), lambda s: None)
    with pytest.raises(p.ErroAcao):
        p.mesclar_pr(api, _decisao(**decisao), _atual(**atual), lambda s: None)
    assert api.escritas == []


def test_erro_de_api_na_escrita_sobe():
    api = FalsoGithub({}, status_escrita=409)
    with pytest.raises(p.ErroApi):
        p.mesclar_pr(api, _decisao(), _atual(), lambda s: None)


def test_descartar_em_synchronize_descarta_review_do_app_velha_ou_todas():
    reviews = [
        {"id": 10, "user": {"login": APP}, "state": "APPROVED", "commit_id": "velho"},
        {"id": 11, "user": {"login": APP}, "state": "APPROVED", "commit_id": SHA},
        {"id": 12, "user": {"login": "humano"}, "state": "APPROVED", "commit_id": "velho"},
    ]
    api = FalsoGithub({f"/repos/{REPO}/pulls/7/reviews": reviews})
    ids = p.descartar_reviews_app(api, api, _decisao(aprovar=True, descartar=True), _atual(), lambda s: None)
    assert ids == [10]
    api2 = FalsoGithub({f"/repos/{REPO}/pulls/7/reviews": reviews})
    ids2 = p.descartar_reviews_app(api2, api2, _decisao(aprovar=False, descartar=True), _atual(), lambda s: None)
    assert ids2 == [10, 11]
    assert all(m == "PUT" and c.endswith("/dismissals") for m, c, _ in api2.escritas)


def test_comentario_unico_cria_e_depois_atualiza_pelo_marcador():
    caminho = f"/repos/{REPO}/issues/7/comments"
    vazio = FalsoGithub({caminho: [{"id": 1, "body": f"{p.MARCADOR} falso", "user": {"login": "intruso"}}]})
    assert p.publicar_comentario(vazio, vazio, REPO, 7, "texto", sleep=lambda s: None) == "criado"
    assert vazio.escritas[0][0] == "POST"
    existente = FalsoGithub({caminho: [{"id": 9, "body": f"{p.MARCADOR}\nvelho", "user": {"login": "github-actions[bot]"}}]})
    assert p.publicar_comentario(existente, existente, REPO, 7, "novo", sleep=lambda s: None) == "atualizado"
    assert existente.escritas == [("PATCH", f"/repos/{REPO}/issues/comments/9", {"body": "novo"})]


class _InfraFalso:
    def __init__(self, texto, status=200):
        self.texto, self.status = texto, status

    def get(self, url, cabecalhos):
        return type("R", (), {"status": self.status, "corpo": self.texto.encode("utf-8")})()


AUTORIZADOS_YAML = "versao_esquema: 1\nproduto: dsp\ntime_autorizado_dtp:\n  - DTP-User\n"


def test_executar_avaliacao_publica_comentario_e_nao_aprova_nem_mescla():
    api = FalsoGithub(_api_basica(**{f"/repos/{REPO}/issues/7/comments": []}))
    entrada, resultado, decisao, texto = p.executar_avaliacao(
        _config(), SoLeitura(api), api, _InfraFalso(AUTORIZADOS_YAML), MANIFESTO, None, lambda s: None
    )
    assert resultado.aprovar and decisao.aprovar and decisao.descartar  # há review velha do App
    assert texto.startswith(p.MARCADOR)
    assert [e[0] for e in api.escritas] == ["POST"]  # só o comentário
    assert "issues/7/comments" in api.escritas[0][1]


def test_executar_avaliacao_sem_lista_de_autorizados_nao_aprova():
    api = FalsoGithub(_api_basica(**{f"/repos/{REPO}/issues/7/comments": []}))
    _, resultado, decisao, _ = p.executar_avaliacao(
        _config(), SoLeitura(api), api, _InfraFalso("", status=404), MANIFESTO, None, lambda s: None
    )
    assert not resultado.aprovar and not decisao.aprovar
    assert "R7" in {r.id for r in resultado.falhas}


def test_decisao_vai_e_volta_pelo_arquivo(tmp_path):
    d = _decisao()
    d.salvar(tmp_path / "d.json")
    assert p.Decisao.carregar(tmp_path / "d.json") == d


def test_main_sem_configuracao_sai_com_2(capsys):
    assert p.main(["avaliar"], env={}) == 2
    assert p.main(["avaliar"], env={"PROMOCAO_DECISAO": "x.json"}) == 2
