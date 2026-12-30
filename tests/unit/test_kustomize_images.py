from pathlib import Path

from rerdeploy import kustomize_images

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"
BACK = "ghcr.io/exemplo-org/app-backend"
FRONT = "ghcr.io/exemplo-org/app-frontend"
MANUAL = "ghcr.io/exemplo-org/app-manual"
DB = "ghcr.io/exemplo-org/app-db"
NOVO = "sha256:" + "a" * 64

MAPEAMENTO = {
    BACK: {"pin": "digest", "automatico": True},
    FRONT: {"pin": "digest", "automatico": True},
    MANUAL: {"pin": "digest", "automatico": False},
    DB: {"pin": "newTag", "automatico": True},
}


def _fixture(nome: str) -> str:
    return (FIXTURES / nome).read_bytes().decode("utf-8")


def test_troca_digest_e_preserva_rollback():
    texto = _fixture("dsp_dev_kustomization.yaml")
    saida = kustomize_images.atualizar(texto, {BACK: {"digest": NOVO, "tag": "0.0.5-dev"}}, MAPEAMENTO)
    assert f"    digest: {NOVO}\n" in saida
    assert (
        "    # 0.0.5-dev (release/dev). Rollback: 0.0.4-dev, digest sha256:" + "2" * 64 + "\n"
    ) in saida
    antes, depois = texto.splitlines(), saida.splitlines()
    assert len(antes) == len(depois)
    diferentes = [i for i, (a, b) in enumerate(zip(antes, depois)) if a != b]
    assert len(diferentes) == 2  # só o comentário e o digest da entrada


def test_preserva_crlf_e_linhas_fora_do_bloco():
    texto = _fixture("dsp_dev_kustomization.yaml").replace("\n", "\r\n")
    saida = kustomize_images.atualizar(texto, {FRONT: {"digest": NOVO, "tag": "0.0.5-dev"}}, MAPEAMENTO)
    assert "\n" not in saida.replace("\r\n", "")
    assert saida.endswith("secret exemplo\r\n")
    assert saida.split("images:")[0] == texto.split("images:")[0]
    assert "Rollback: 0.0.4-dev, digest sha256:" + "4" * 64 + "\r\n" in saida


def test_automatico_falso_fica_intacto():
    texto = _fixture("dsp_dev_kustomization.yaml")
    saida = kustomize_images.atualizar(texto, {MANUAL: {"digest": NOVO, "tag": "0.0.5-dev"}}, MAPEAMENTO)
    assert saida == texto


def test_idempotente_e_digest_igual_nao_muda():
    texto = _fixture("dsp_dev_kustomization.yaml")
    upd = {BACK: {"digest": NOVO, "tag": "0.0.5-dev"}, DB: {"digest": NOVO, "tag": "0.0.2-dev"}}
    uma = kustomize_images.atualizar(texto, upd, MAPEAMENTO)
    assert kustomize_images.atualizar(uma, upd, MAPEAMENTO) == uma
    igual = {BACK: {"digest": "sha256:" + "2" * 64, "tag": "0.0.4-dev"}}
    assert kustomize_images.atualizar(texto, igual, MAPEAMENTO) == texto


def test_pin_newtag_grava_tag_sem_comentario_e_remove_digest():
    texto = _fixture("dsp_dev_kustomization.yaml")
    saida = kustomize_images.atualizar(texto, {DB: {"digest": NOVO, "tag": "0.0.2-dev"}}, MAPEAMENTO)
    assert "    newTag: 0.0.2-dev\n" in saida
    assert saida.count("Rollback") == 2

    # Entrada com os dois campos por engano: sobra só o do pin.
    errado = texto.replace("    newTag: 0.0.1-dev\n", "    newTag: 0.0.1-dev\n    digest: " + NOVO + "\n")
    saida = kustomize_images.atualizar(errado, {DB: {"digest": NOVO, "tag": "0.0.2-dev"}}, MAPEAMENTO)
    assert "    newTag: 0.0.2-dev\n" in saida
    assert saida.count(f"digest: {NOVO}") == 0


def test_pin_digest_remove_newtag_e_cria_comentario_com_name_curto():
    texto = _fixture("rer_dev_kustomization.yaml")
    mapa = {"exemplo-geoserver": {"pin": "digest", "automatico": True}}
    saida = kustomize_images.atualizar(
        texto, {"exemplo-geoserver": {"digest": NOVO, "tag": "1.0.4-dev"}}, mapa
    )
    assert "newTag" not in saida
    assert f"    digest: {NOVO}\n" in saida
    assert "    # 1.0.4-dev (release/dev). Rollback: 1.0.3-dev\n" in saida
    assert "    newName: ghcr.io/exemplo-org/exemplo-geoserver\n" in saida
