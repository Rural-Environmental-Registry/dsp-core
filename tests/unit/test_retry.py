from rerdeploy import retry
from rerdeploy.retry import RespostaHttp, chamar_com_retry, deve_repetir_build, falha_transitoria


def test_classifica_falhas_transitorias_e_permanentes():
    assert falha_transitoria("fatal: unable to access 'https://x': Could not resolve host")
    assert falha_transitoria("error: RPC failed; curl 56")
    assert falha_transitoria("Error: connection timed out")
    assert not falha_transitoria("ERROR: failed to solve: Dockerfile:3 syntax error")
    assert not falha_transitoria("")


def test_uma_nova_tentativa_por_commit():
    log = "connection reset by peer"
    assert deve_repetir_build(log, 0)
    assert not deve_repetir_build(log, 1)
    assert not deve_repetir_build("erro de compilação", 0)


def test_padroes_configuraveis():
    assert deve_repetir_build("falha xyz", 0, padroes=(r"xyz",))


class _Chamadas:
    def __init__(self, respostas):
        self.respostas = list(respostas)
        self.n = 0
        self.esperas = []

    def __call__(self):
        r = self.respostas[min(self.n, len(self.respostas) - 1)]
        self.n += 1
        return r


def _executar(respostas):
    c = _Chamadas(respostas)
    r = chamar_com_retry(c, sleep=c.esperas.append)
    return r, c


def test_sucesso_nao_espera():
    r, c = _executar([RespostaHttp(200)])
    assert r.status == 200 and c.n == 1 and c.esperas == []


def test_5xx_ate_recuperar():
    r, c = _executar([RespostaHttp(502), RespostaHttp(503), RespostaHttp(200)])
    assert r.status == 200 and c.n == 3 and c.esperas == [5, 15]


def test_5xx_persistente_esgota_com_recuo_5_15_45():
    r, c = _executar([RespostaHttp(500)])
    assert r.status == 500 and c.n == 4 and c.esperas == [5, 15, 45]
    assert retry.RECUOS_SEGUNDOS == (5, 15, 45)


def test_limite_de_taxa_429_e_403_com_remaining_zero():
    r, c = _executar([RespostaHttp(429), RespostaHttp(200)])
    assert r.status == 200 and c.esperas == [5]
    r, c = _executar([RespostaHttp(403, {"x-ratelimit-remaining": "0"}), RespostaHttp(200)])
    assert r.status == 200 and c.esperas == [5]
    r, c = _executar([RespostaHttp(403, {"X-RateLimit-Remaining": "0"}), RespostaHttp(200)])
    assert r.status == 200


def test_outros_4xx_nao_repetem():
    for resp in (RespostaHttp(404), RespostaHttp(422), RespostaHttp(403), RespostaHttp(403, {"X-RateLimit-Remaining": "50"})):
        r, c = _executar([resp])
        assert r is resp and c.n == 1 and c.esperas == []