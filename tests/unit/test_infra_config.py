"""Testes de infra_config com fixtures sintéticas e cliente falso (sem rede)."""

import pytest

from rerdeploy import infra_config as ic

LOGINS = ["Pessoa-A", "pessoa-b", "PESSOA-C"]

MAPEAMENTO = """\
versao_esquema: 1
produto: dsp
imagens:
  servico-x: { pin: digest, automatico: true }
  banco-y:   { pin: newTag, automatico: false }
"""

AUTORIZADOS = "versao_esquema: 1\nproduto: dsp\ntime_autorizado_dtp:\n" + "".join(
    f"  - {login}\n" for login in LOGINS
)


class Resp:
    def __init__(self, status, corpo=b""):
        self.status = status
        self.corpo = corpo


class ClienteFalso:
    def __init__(self, status=200, corpo=b""):
        self.resposta = Resp(status, corpo)
        self.chamadas = []

    def get(self, url, cabecalhos):
        self.chamadas.append((url, dict(cabecalhos)))
        return self.resposta


def test_ler_arquivo_ok_usa_get_raw_sem_token_na_url():
    c = ClienteFalso(200, "texto ç".encode())
    assert ic.ler_arquivo(c, ic.REPOSITORIO_INFRA, ic.CAMINHO_AUTORIZADOS_DSP) == "texto ç"
    url, cab = c.chamadas[0]
    assert url == (
        "https://api.github.com/repos/Rural-Environmental-Registry/rer-infra/"
        "contents/dsp/deploy-config/autorizados.yaml?ref=main"
    )
    assert cab["Accept"] == "application/vnd.github.raw"
    assert "Authorization" not in cab


def test_ler_arquivo_404_erro_sem_conteudo():
    c = ClienteFalso(404, b"segredo pessoa-a")
    with pytest.raises(ic.ErroInfraConfig) as e:
        ic.ler_arquivo(c, ic.REPOSITORIO_INFRA, "dsp/deploy-config/x.yaml")
    assert "404" in str(e.value) and "dsp/deploy-config/x.yaml" in str(e.value)
    assert "segredo" not in str(e.value) and "pessoa-a" not in str(e.value)


def test_mapeamento_ok():
    dados = ic.carregar_mapeamento(MAPEAMENTO)
    assert set(dados["imagens"]) == {"servico-x", "banco-y"}


@pytest.mark.parametrize("texto", ["a: [", "- lista\n- solta", "", "x: 1"])
def test_mapeamento_yaml_ou_estrutura_invalida(texto):
    with pytest.raises(ic.ErroInfraConfig):
        ic.carregar_mapeamento(texto)


@pytest.mark.parametrize(
    "troca",
    [
        ("pin: digest", "pin: tag"),
        ("automatico: true", "automatico: sim"),
        ("versao_esquema: 1", "versao_esquema: 2"),
        ("produto: dsp", "produto: ''"),
    ],
)
def test_mapeamento_campos_invalidos(troca):
    with pytest.raises(ic.ErroInfraConfig):
        ic.carregar_mapeamento(MAPEAMENTO.replace(*troca))


def test_autorizados_normaliza_minusculas():
    assert ic.carregar_autorizados(AUTORIZADOS) == frozenset(
        {"pessoa-a", "pessoa-b", "pessoa-c"}
    )


@pytest.mark.parametrize(
    "texto",
    [
        "versao_esquema: 1\nproduto: dsp\ntime_autorizado_dtp: []\n",
        "versao_esquema: 1\nproduto: dsp\ntime_autorizado_dtp: [pessoa-a, '']\n",
        "versao_esquema: 1\nproduto: dsp\ntime_autorizado_dtp: [pessoa-a, 7]\n",
        "versao_esquema: 1\nproduto: dsp\ntime_autorizado_dtp: pessoa-a\n",
        "versao_esquema: 1\nproduto: dsp\n",
        "pessoa-a: [",
    ],
)
def test_autorizados_invalido_sem_vazar_logins(texto):
    with pytest.raises(ic.ErroInfraConfig) as e:
        ic.carregar_autorizados(texto)
    assert "pessoa-a" not in str(e.value)


def test_autor_autorizado_ignora_maiusculas():
    aut = ic.carregar_autorizados(AUTORIZADOS)
    assert ic.autor_autorizado("PESSOA-a", aut)
    assert ic.autor_autorizado("pessoa-c", aut)
    assert not ic.autor_autorizado("outra-pessoa", aut)
    assert not ic.autor_autorizado("", aut)


def test_erros_nao_contem_nenhum_login_da_fixture():
    textos = [
        AUTORIZADOS.replace("versao_esquema: 1", "versao_esquema: 9"),
        AUTORIZADOS + "  - [\n",
        AUTORIZADOS.replace("time_autorizado_dtp", "outra_chave"),
    ]
    for texto in textos:
        with pytest.raises(ic.ErroInfraConfig) as e:
            ic.carregar_autorizados(texto)
        msg = str(e.value).lower()
        assert not any(login.lower() in msg for login in LOGINS)


def test_carregar_do_infra_le_os_dois_caminhos():
    lidos = []

    def leitor(cliente, repo, caminho, ref):
        lidos.append((repo, caminho, ref))
        return MAPEAMENTO if caminho == ic.CAMINHO_MAPEAMENTO_DSP else AUTORIZADOS

    mapa, aut = ic.carregar_do_infra(object(), leitor=leitor)
    assert "servico-x" in mapa["imagens"] and "pessoa-a" in aut
    assert [c for _, c, _ in lidos] == [ic.CAMINHO_MAPEAMENTO_DSP, ic.CAMINHO_AUTORIZADOS_DSP]
