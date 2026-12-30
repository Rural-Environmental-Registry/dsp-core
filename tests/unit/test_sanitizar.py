import pytest

from rerdeploy.sanitizar import MASCARA_HOST, MASCARA_IP, sanitizar

GH = "ghp_" + "A1b2C3d4E5" * 3
PEM = "-----BEGIN RSA PRIVATE KEY-----\nMIIEabc\ndef==\n-----END RSA PRIVATE KEY-----"
JWT = "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0In0.c2lnbmF0dXJl"


@pytest.mark.parametrize(
    "segredo",
    [
        GH,
        "gho_" + "x" * 30,
        "ghs_" + "y" * 30,
        "ghu_" + "z" * 30,
        "github_pat_" + "Ab1_" * 10,
        JWT,
        "Bearer abcdef1234567890",
        "10.1.2.3",
        "10.255.0.9",
        "app01.dtp.internal",
        "db.ns.svc.cluster.local",
    ],
)
def test_remove_cada_padrao_e_e_idempotente(segredo):
    texto = f"antes {segredo} depois"
    saida = sanitizar(texto)
    assert segredo.split()[-1] not in saida
    assert saida.startswith("antes ") and saida.endswith(" depois")
    assert sanitizar(saida) == saida


def test_remove_bloco_pem_multilinha():
    saida = sanitizar(f"x\n{PEM}\ny")
    assert "MIIE" not in saida and "PRIVATE KEY" not in saida
    assert saida.startswith("x\n") and saida.endswith("\ny")


def test_pem_sem_fim_mascara_ate_o_final():
    saida = sanitizar("a -----BEGIN PRIVATE KEY-----\nSEGREDO")
    assert "SEGREDO" not in saida


def test_ip_fora_da_rede_10_e_texto_comum_ficam():
    texto = "IP 192.168.0.1, 110.1.2.3, versão 1.10.2.3 e host github.com"
    assert sanitizar(texto) == texto


def test_ip_10_com_pontuacao_no_fim():
    assert sanitizar("falha em 10.0.0.1.") == f"falha em {MASCARA_IP}."


def test_sufixos_de_host_parametrizados():
    assert "meu.exemplo.corp" not in sanitizar("x meu.exemplo.corp y", sufixos_host=("exemplo.corp",))
    assert sanitizar("x meu.exemplo.corp y") == "x meu.exemplo.corp y"
    assert MASCARA_HOST in sanitizar("x a.lan y")
    assert sanitizar("x a.lan y", sufixos_host=()) == "x a.lan y"


def test_texto_sem_segredos_nao_muda():
    assert sanitizar("Build ok em 12s") == "Build ok em 12s"