"""Testes offline: pontuacao, slots, parada otima, plano, leitura de trava.

    python -m pytest -q
"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from agenda import Jogo
from lineup import cabe, elenco_minimo_ok, otimizar, starting_slots
from lockin import (Opcao, Planejador, decidir_travas, e_max, escalar_dia,
                    valor_semanal, valor_sequencia)
from modelo import carregar_params, prever_de_log
from scoring import pontos

REGRAS = {"ast": 1.0, "blk": 2.0, "bonus_pt_40p": 2.0, "bonus_pt_50p": 2.0,
          "dd": 1.0, "ff": -2.0, "pts": 0.5, "reb": 1.0, "stl": 2.0, "td": 2.0,
          "tf": -2.0, "to": -1.0, "tpm": 0.5}
SLOTS = ["PG", "SG", "G", "SF", "PF", "F", "C", "UTIL"]
T0 = datetime(2026, 10, 26, 23, 0, tzinfo=timezone.utc)


def _o(pid, dia, mu, sd=6.0, p=1.0):
    return Opcao(pid, f"2026-10-{26 + dia:02d}", T0 + timedelta(days=dia), mu, sd, p)


# -- pontuacao -------------------------------------------------------------
def test_duplo_duplo_e_bonus_cumulativo():
    # 51 pts, 10 reb: 25,5 + 10 + dd 1 + bonus 40 (2) + bonus 50 (2)
    assert pontos({"pts": 51, "reb": 10}, REGRAS) == pytest.approx(40.5)


def test_triplo_duplo_paga_dd_e_td():
    s = {"pts": 10, "reb": 10, "ast": 10}
    assert pontos(s, REGRAS) == pytest.approx(5 + 10 + 10 + 1 + 2)


def test_projecao_respeita_dd_fracionario():
    assert pontos({"pts": 20, "dd": 0.5}, REGRAS) == pytest.approx(10.5)


# -- slots -------------------------------------------------------------------
def test_elegibilidade_dos_slots():
    assert cabe(["PG"], "G") and cabe(["SG"], "G") and not cabe(["SF"], "G")
    assert cabe(["PF"], "F") and cabe(["C"], "UTIL") and not cabe(["C"], "F")


def test_starting_slots_ignora_banco():
    assert starting_slots(SLOTS + ["BN", "BN", "IR"]) == SLOTS


def test_otimizar_e_exato_com_posicao_cruzada():
    # o PG/SF tem que ir pro SF, senao o SF fica vazio
    pos = {"a": ["PG", "SF"], "b": ["PG"], "c": ["SG"], "d": ["PF"], "e": ["C"]}
    assign, total = otimizar(["PG", "SG", "SF", "PF", "C"], list(pos),
                             lambda p, i: 1.0, lambda p: pos[p])
    assert None not in assign and total == 5


def test_elenco_minimo():
    assert not elenco_minimo_ok([["PG"], ["SG"], ["SF"], ["PF"]], SLOTS)
    ok = [["PG"], ["SG"], ["PG"], ["SF"], ["PF"], ["SF"], ["C"], ["C"]]
    assert elenco_minimo_ok(ok, SLOTS)


# -- parada otima ---------------------------------------------------------
def test_e_max_limites():
    assert e_max(20, 0, 10) == 20
    assert e_max(20, 0, 30) == 30
    assert e_max(20, 6, -100) == pytest.approx(20, abs=1e-6)


def test_mais_jogos_vale_mais_e_variancia_vale_mais():
    assert valor_semanal(20, 6, 1, 4) > valor_semanal(20, 6, 1, 3) > valor_semanal(20, 6, 1, 1)
    assert valor_semanal(20, 9, 1, 3) > valor_semanal(20, 5, 1, 3)
    # um jogo so: e a media
    assert valor_semanal(20, 6, 1, 1) == pytest.approx(20, abs=0.01)


def test_mesmo_dia_conta_um_so():
    um = valor_sequencia([_o("a", 0, 20)])
    dois_mesmo_dia = valor_sequencia([_o("a", 0, 20), _o("b", 0, 15)])
    assert dois_mesmo_dia == pytest.approx(um)


def test_slot_sem_jogo_vale_zero():
    assert valor_sequencia([]) == 0.0


# -- decisao de travar ----------------------------------------------------
def _elenco():
    pos = {"pg": ["PG"], "sg": ["SG"], "g2": ["PG", "SG"], "sf": ["SF"],
           "pf": ["PF"], "f2": ["SF", "PF"], "c": ["C"], "u": ["C", "PF"]}
    fut = {p: [_o(p, 1, 20), _o(p, 3, 20), _o(p, 5, 20)] for p in pos}
    return pos, fut


def test_placar_alto_trava_baixo_passa():
    pos, fut = _elenco()
    alto = decidir_travas(SLOTS, list(range(8)), fut, lambda p: pos[p], [(0, "pg", 40.0)])
    baixo = decidir_travas(SLOTS, list(range(8)), fut, lambda p: pos[p], [(0, "pg", 8.0)])
    assert alto[0].travar and not baixo[0].travar
    assert 15 < alto[0].limiar < 35


def test_sem_jogo_futuro_trava_qualquer_coisa():
    pos, fut = _elenco()
    vazio = {p: [] for p in fut}
    d = decidir_travas(SLOTS, list(range(8)), vazio, lambda p: pos[p], [(0, "pg", 3.0)])
    assert d[0].travar and d[0].limiar == pytest.approx(0)


def test_reserva_que_joga_depois_sobe_o_limiar():
    """O substituto no banco e o 'outro entrar no lugar e fazer mais'."""
    fut = {"pg": [_o("pg", 1, 20), _o("pg", 3, 20)]}
    sem = Planejador(["PG"], fut, lambda p: ["PG"]).limiar([0], 0, "pg")
    fut2 = dict(fut, banco=[_o("banco", 2, 25), _o("banco", 4, 25)])
    com = Planejador(["PG"], fut2, lambda p: ["PG"]).limiar([0], 0, "pg")
    assert com > sem + 2


def test_util_custa_mais_que_c():
    """Travar no UTIL fecha o slot que todo mundo aceita: limiar maior."""
    pos = {"c1": ["C"], "c2": ["C"], "g": ["PG"]}
    fut = {"c1": [_o("c1", 2, 20)], "c2": [_o("c2", 3, 20)], "g": [_o("g", 2, 20)]}
    pl = Planejador(["C", "UTIL"], fut, lambda p: pos[p])
    assert pl.limiar([0, 1], 1, "c1") >= pl.limiar([0, 1], 0, "c1") - 1e-9


def test_trava_no_slot_que_menos_custa():
    """Pivo no UTIL trava no C: o UTIL ainda serve pro armador de quinta."""
    pos = {"c": ["C"], "g": ["PG"]}
    fut = {"c": [_o("c", 5, 20)], "g": [_o("g", 3, 25)]}
    t = decidir_travas(["C", "UTIL"], [0, 1], fut, lambda p: pos[p], [(1, "c", 30.0)])[0]
    assert t.travar and t.j == 0 and t.mover
    assert t.limiar < t.limiar_atual
    fixo = decidir_travas(["C", "UTIL"], [0, 1], fut, lambda p: pos[p], [(1, "c", 30.0)],
                          mover=False)[0]
    assert fixo.j == 1 and not fixo.mover


def test_nunca_trava_no_util_com_slot_restrito_aberto():
    """Nada travado, armador no UTIL: trava no PG/G, nunca no UTIL, mesmo
    quando a conta gulosa acha os dois parecidos (bug de 15/12/2026)."""
    import random
    slots = ["PG", "SG", "G", "SF", "PF", "F", "C", "UTIL"]
    rng = random.Random(1)
    POS = ["PG", "SG", "SF", "PF", "C"]
    for _ in range(60):
        pos = {f"p{k}": list({rng.choice(POS), rng.choice(POS)}) for k in range(1, 13)}
        pos["a"] = ["PG"]
        fut = {p: [_o(p, d, rng.uniform(15, 45)) for d in sorted(rng.sample(range(1, 7), 2))]
               for p in pos if p != "a"}
        t = decidir_travas(slots, list(range(8)), fut, lambda p: pos[p], [(7, "a", 60.0)])[0]
        assert t.travar and slots[t.j] == "PG"


def test_slot_flexivel_nunca_ganha_do_restrito_em_qualquer_posicao():
    """A regra vale pra toda posicao: F x PF, F x SF, G x SG, UTIL x C..."""
    import random
    slots = ["PG", "SG", "G", "SF", "PF", "F", "C", "UTIL"]
    rng = random.Random(3)
    POS = ["PG", "SG", "SF", "PF", "C"]
    for cur, pp, certo in [(5, "PF", "PF"), (5, "SF", "SF"), (2, "SG", "SG"),
                           (2, "PG", "PG"), (7, "C", "C"), (7, "PF", "PF")]:
        for _ in range(25):
            pos = {f"p{k}": list({rng.choice(POS), rng.choice(POS)}) for k in range(12)}
            pos["a"] = [pp]
            fut = {p: [_o(p, d, rng.uniform(15, 45)) for d in sorted(rng.sample(range(1, 7), 2))]
                   for p in pos if p != "a"}
            t = decidir_travas(slots, list(range(8)), fut, lambda p: pos[p], [(cur, "a", 60.0)])[0]
            assert slots[t.j] == certo


def test_sf_pf_vai_pro_slot_que_o_resto_nao_precisa():
    """SF/PF no UTIL, banco cheio de SF e nenhum PF: trava no PF."""
    slots = ["PG", "SG", "G", "SF", "PF", "F", "C", "UTIL"]
    pos = {"a": ["SF", "PF"], "s1": ["SF"], "s2": ["SF"], "s3": ["SF"], "c": ["C"], "g": ["PG"]}
    fut = {p: [_o(p, 2, 25), _o(p, 4, 25)] for p in pos if p != "a"}
    t = decidir_travas(slots, list(range(8)), fut, lambda p: pos[p], [(7, "a", 60.0)])[0]
    assert t.travar and slots[t.j] == "PF"


def test_nao_move_pro_slot_de_quem_esta_em_quadra():
    pos = {"c": ["C"], "g": ["PG"]}
    fut = {"c": [_o("c", 5, 20)], "g": [_o("g", 3, 25)]}
    t = decidir_travas(["C", "UTIL"], [0, 1], fut, lambda p: pos[p], [(1, "c", 30.0)],
                       bloqueados={0})[0]
    assert t.j == 1 and not t.mover


def _noite_21_12():
    """O elenco de 21/12/2026: nada travado, KAT no F, Camara no PF, os dois
    (e mais cinco titulares) jogaram na mesma noite."""
    pos = {"giddey": ["PG", "SG"], "maxey": ["PG"], "castle": ["PG", "SF", "SG"],
           "mpj": ["PF", "SF"], "camara": ["PF", "SF", "SG"], "kat": ["C", "PF"],
           "gafford": ["C"], "clingan": ["C"], "naw": ["PG", "SF", "SG"],
           "black": ["PG", "SF", "SG"], "queen": ["C", "PF"], "acuff": ["PG", "SG"]}
    mu = {"giddey": 27, "maxey": 27, "castle": 25, "mpj": 23, "camara": 17, "kat": 29,
          "gafford": 16, "clingan": 20, "naw": 20, "black": 19, "queen": 23, "acuff": 17}
    fut = {p: [_o(p, 2, mu[p]), _o(p, 4, mu[p])] for p in pos}
    atual = ["giddey", "maxey", "castle", "mpj", "camara", "kat", "gafford", "clingan"]
    placar = {"giddey": 36.0, "maxey": 17.5, "castle": 22.5, "mpj": 20.5, "camara": 11.0,
              "kat": 45.0, "clingan": 12.0}
    return pos, fut, atual, [(i, p, placar[p]) for i, p in enumerate(atual) if p in placar]


def test_troca_de_lugar_com_titular_que_tambem_jogou():
    """O PF do Camara (que passou) nao esta ocupado: os dois trocam. O bot
    mandou travar o KAT no F (21/12/2026)."""
    from lockin import depois_das_travas
    pos, fut, atual, cands = _noite_21_12()
    ds = decidir_travas(SLOTS, list(range(8)), fut, lambda p: pos[p], cands)
    kat = next(t for t in ds if t.pid == "kat")
    camara = next(t for t in ds if t.pid == "camara")
    assert kat.travar and SLOTS[kat.j] in ("PF", "C") and not camara.travar
    dep = depois_das_travas(SLOTS, list(range(8)), atual, ds, lambda p: pos[p])
    # quem jogou continua escalado; so quem ainda nao jogou pode ir pro banco
    assert dep[kat.j] == "kat" and {p for _, p, _ in cands} <= set(dep)
    assert all(cabe(pos[p], SLOTS[i]) for i, p in enumerate(dep) if p and p != "maxey")


def test_nenhuma_trava_no_flexivel_com_restrito_livre_em_noite_cheia():
    """Todos os titulares jogaram na mesma noite, com slots ja travados e
    slots em quadra: nenhuma trava fica num slot que podia ser trocado por
    um mais restrito, e a troca nunca tira do time quem ainda decide."""
    import random
    from lockin import depois_das_travas, mais_restrito
    rng = random.Random(11)
    POS = ["PG", "SG", "SF", "PF", "C"]
    travas = 0
    for _ in range(60):
        pos = {f"p{k}": list({rng.choice(POS), rng.choice(POS)}) for k in range(13)}
        asg, _v = otimizar(SLOTS, list(pos), lambda p, i: rng.random() + 1, lambda p: pos[p])
        ab = [i for i in range(8) if rng.random() < 0.85 and asg[i]]
        quadra = {i for i in ab if rng.random() < 0.15}
        fora = {asg[i] for i in range(8) if i not in ab}
        fut = {p: [_o(p, d, rng.uniform(12, 32)) for d in sorted(rng.sample(range(1, 7), 2))]
               for p in pos if p not in fora}
        cands = [(i, asg[i], rng.uniform(10, 45)) for i in ab if i not in quadra]
        ds = decidir_travas(SLOTS, ab, fut, lambda p: pos[p], cands, bloqueados=quadra)
        usa = {t.j: t.pid for t in ds if t.travar}
        travas += len(usa)
        assert len(usa) == sum(t.travar for t in ds) and not set(usa) & quadra
        dep = depois_das_travas(SLOTS, ab, asg, ds, lambda p: pos[p], quadra)
        assert {p for p in dep if p} == {p for p in asg if p}
        assert all(cabe(pos[p], SLOTS[i]) for i, p in enumerate(dep) if p)
        resto = [t.pid for t in ds if not t.travar]
        for j, p in usa.items():
            for k in ab:
                if k in usa or k in quadra or not cabe(pos[p], SLOTS[k]) \
                        or not mais_restrito(SLOTS[k], SLOTS[j]):
                    continue
                # so vale ficar no flexivel se a troca deixasse alguem sem slot
                sobra = [x for x in ab if x not in quadra and x != k and (x == j or x not in usa)]
                a, _v = otimizar([SLOTS[x] for x in sobra], resto, lambda q, i: 1.0,
                                 lambda q: pos[q])
                assert sum(x is not None for x in a) < len(resto)
    assert travas > 80


def test_mensagem_da_troca_de_lugar_e_do_prazo():
    """A mensagem diz pra onde vai cada um, e o prazo e o do dono do slot
    quando ele joga antes."""
    import re
    import run_escalacao as r
    pos, fut, atual, cands = _noite_21_12()
    ds = decidir_travas(SLOTS, list(range(8)), fut, lambda p: pos[p], cands)
    kat = next(t for t in ds if t.pid == "kat")
    prox = {p: [SimpleNamespace(inicio=T0 + timedelta(days=d))] for p, d in
            zip(pos, [2] * len(pos))}
    prox["kat"] = [SimpleNamespace(inicio=T0 + timedelta(days=4))]
    est = SimpleNamespace(slots=SLOTS, abertos=list(range(8)), atual=atual,
                          em_andamento=lambda p, a: None, restantes=lambda p, a: prox[p],
                          ultimo_encerrado=lambda p, a: None)
    ctx = SimpleNamespace(agora=T0, tz=timezone.utc, cfg={}, name=lambda p: p.title(),
                          posicoes=lambda p: pos[p], hora=lambda dt, f="": dt.strftime(f or "%H"))
    dono = atual[kat.j]
    assert r.prazo_trava(ctx, est, kat) == prox[dono][0].inicio
    txt = re.sub("<[^>]+>", "", "\n".join(r.linhas_travas(ctx, est, ds)))
    assert f"TRAVE Kat no {SLOTS[kat.j]}" in txt
    assert f"mova do F pro {SLOTS[kat.j]}" in txt and f"{dono.title()} vai pro" in txt
    # quem vai travar noutro slot nunca aparece como "tire"
    assert r.sai_do_slot(ctx, est, "kat", ds).startswith("mova Kat pro")
    assert r.sai_do_slot(ctx, est, "camara", ds) == "tire Camara"


def test_quem_mudou_de_posicao_fica_no_slot_em_que_esta():
    """O Maxey virou so PG e segue no SG: vale no SG, e em nenhum outro novo."""
    from contexte import Context
    ctx = Context(cfg={}, args=None, sl=None, agenda=None, season=2026, regras={},
                  agora=T0, tz=timezone.utc,
                  pool={"m": {"fantasy_positions": ["PG"]}, "c": {"fantasy_positions": ["C"]}},
                  no_slot={"m": "SG", "c": "F"})
    assert cabe(ctx.posicoes("m"), "SG") and cabe(ctx.posicoes("m"), "PG")
    assert not cabe(ctx.posicoes("m"), "SF") and ctx.pos("m") == "PG"
    assert cabe(ctx.posicoes("c"), "F") and not cabe(ctx.posicoes("c"), "PF")
    e = escalar_dia(["PG", "SG"], [0, 1], {}, {"m": _o("m", 0, 25)}, {}, ctx.posicoes,
                    [None, "m"], remanejar=2.0)
    assert e.lineup == [None, "m"]


def _cenario_espera():
    """A fez o placar no G e so joga de novo sabado. B (variancia alta) joga
    amanha no UTIL; C joga qua e qui. Se B explodir e fechar o UTIL, o G
    vira o unico slot pro C: ai vale mais soltar o A."""
    pos = {"a": ["PG"], "b": ["PG"], "c": ["PG"]}
    fut = {"a": [_o("a", 5, 20)], "b": [_o("b", 1, 25, sd=12)],
           "c": [_o("c", 3, 30, sd=8), _o("c", 4, 30, sd=8)]}
    return pos, fut


def test_segura_quando_os_outros_podem_mudar_a_conta():
    pos, fut = _cenario_espera()
    t = decidir_travas(["G", "UTIL"], [0, 1], fut, lambda p: pos[p], [(0, "a", 28.0)],
                       esperar=True)[0]
    assert t.pontos > t.limiar                # pela conta de agora, travaria
    assert t.segurar and not t.travar
    assert 0.5 < t.espera.p_trava < 0.95      # as vezes solta o slot depois


def test_placar_muito_alto_trava_mesmo_podendo_esperar():
    pos, fut = _cenario_espera()
    t = decidir_travas(["G", "UTIL"], [0, 1], fut, lambda p: pos[p], [(0, "a", 40.0)],
                       esperar=True)[0]
    assert t.travar and not t.segurar


def test_segura_pra_escolher_o_slot_depois():
    """A (SF/PF) foi bem no UTIL, mas ainda nao se sabe quem mais vai bem.
    Amanha B (SF) e C (PF) jogam; depois D (SF) e E (PF). Se B explodir e
    fechar o SF, o A trava no PF e o UTIL fica pro D e o E. So existe essa
    escolha se der pra mover o A de slot antes de travar."""
    pos = {"a": ["SF", "PF"], "b": ["SF"], "c": ["PF"], "d": ["SF"], "e": ["PF"]}
    fut = {"a": [_o("a", 6, 22)], "b": [_o("b", 1, 24, sd=12)], "c": [_o("c", 1, 24, sd=12)],
           "d": [_o("d", 4, 27)], "e": [_o("e", 5, 27)]}
    S = ["SF", "PF", "UTIL"]

    def dec(mover):
        return decidir_travas(S, [0, 1, 2], fut, lambda p: pos[p], [(2, "a", 34.0)],
                              esperar=True, mover=mover)[0]
    assert dec(True).segurar
    fixo = dec(False)
    assert fixo.travar and fixo.espera.ganho < 0.1


def test_sem_jogo_dos_outros_antes_do_prazo_nao_segura():
    pos, fut = _cenario_espera()
    fut["a"] = [_o("a", 1, 20)]               # A joga amanha: nada informa antes
    t = decidir_travas(["G", "UTIL"], [0, 1], fut, lambda p: pos[p], [(0, "a", 28.0)],
                       esperar=True)[0]
    assert not t.segurar and t.espera.ate is None


def test_segurado_estaciona_no_slot_que_ninguem_usa():
    """Pivo segurado no UTIL vai pro C: o armador de hoje precisa do UTIL."""
    from run_escalacao import estacionar
    from lockin import Trava
    slots = ["C", "UTIL"]
    pos = {"c": ["C"], "g": ["PG"]}
    hoje = {"g": _o("g", 0, 25)}
    fut = {"g": [], "c": []}
    ctx = SimpleNamespace(posicoes=lambda p: pos[p])
    est = SimpleNamespace(slots=slots)
    t = Trava(1, "UTIL", "c", 30.0, 20.0, False, segurar=True)

    def escala(parados):
        ab = [i for i in [0, 1] if i not in parados]
        return escalar_dia(slots, ab, {}, hoje, fut, lambda p: pos[p], [None, None])
    assert estacionar(ctx, est, [t], [0, 1], {}, escala) == {0: "c"}
    assert t.parada == 0


def test_escalacao_poe_quem_joga_hoje_nos_slots_abertos():
    pos = {"a": ["PG"], "b": ["PG", "SG"], "c": ["C"]}
    hoje = {"a": _o("a", 0, 20), "c": _o("c", 0, 25)}
    fut = {"a": [_o("a", 2, 20)], "b": [_o("b", 1, 22)], "c": [_o("c", 3, 25)]}
    e = escalar_dia(["PG", "SG", "C"], [0, 1, 2], {}, hoje, fut, lambda p: pos[p],
                    ["b", None, None])
    assert e.lineup[0] == "a" and e.lineup[2] == "c"
    assert all(g > 0 for g in e.ganho.values())


def test_chance_troca():
    """Troca = nao jogar ou nao passar do limiar."""
    from lockin import chance_troca
    o = Opcao("a", "d", datetime(2026, 1, 1, tzinfo=timezone.utc), 20, 8, 0.9)
    assert chance_troca(o, 0) == pytest.approx(0.1, abs=0.01)     # trave o que vier
    assert chance_troca(o, 20) == pytest.approx(1 - 0.9 * 0.5)    # limiar na media
    assert chance_troca(o, 30) > chance_troca(o, 20)


def test_chance_de_passar_o_placar():
    from lockin import chance_superar
    # um jogo so: e a chance de ele fazer mais que o placar (um pouco abaixo
    # de 50% na media: a mediana do jogo fica abaixo da media)
    assert chance_superar([_o("a", 1, 20, 6)], 20) == pytest.approx(0.46, abs=0.01)
    # mais jogos, mais chances; placar maior, menos
    dois = [_o("a", 1, 20, 6), _o("b", 2, 20, 6)]
    assert chance_superar(dois, 20) > chance_superar([_o("a", 1, 20, 6)], 20)
    assert chance_superar(dois, 30) < chance_superar(dois, 20)
    assert chance_superar([], 10) == 0.0


TABELA_ECART = {
    "tiers": {"estrela 32+": 32, "titular 26-32": 26, "banco 10-18": 10, "terrão <10": 0},
    "faixas": ["0-5", "6-19", "20+"],
    "parte": {t: {"48": 1.0, "24": 0.5, "12": 0.22, "0": 0.0} for t in
              ("estrela 32+", "titular 26-32", "banco 10-18", "terrão <10")},
    "fator": {t: {"12": {"0-5": 1.2, "6-19": 1.0, "20+": 0.4 if t != "banco 10-18" else 2.0}}
              for t in ("estrela 32+", "titular 26-32", "banco 10-18", "terrão <10")},
    "relogio": {"0-5": {"12": [37, 45], "24": [80, 89]}, "6-14": {"12": [35, 43], "24": [78, 88]},
                "15+": {"12": [31, 38], "24": [75, 85]}},
    "intervalo": 14.5}


def test_projecao_ao_vivo(monkeypatch):
    import ecart
    from lockin import projecao_ao_vivo
    # sem tabela: a fracao do relogio
    monkeypatch.setattr(ecart, "tabelas", lambda: None)
    assert projecao_ao_vivo(10, 20, 6, 24) == pytest.approx((20.0, 6 * 0.5 ** 0.5))
    assert projecao_ao_vivo(31, 20, 6, 0) == (31.0, 0.0)     # acabou: o que fez
    # com a tabela: a parte medida do jogo, e o placar no 4o quarto
    monkeypatch.setattr(ecart, "tabelas", lambda: TABELA_ECART)
    assert projecao_ao_vivo(0, 20, 6, 12, 34)[0] == pytest.approx(20 * 0.22)
    assert projecao_ao_vivo(0, 20, 6, 12, 34, 25)[0] == pytest.approx(20 * 0.22 * 0.4)
    assert projecao_ao_vivo(0, 20, 6, 12, 34, 2)[0] == pytest.approx(20 * 0.22 * 1.2)
    assert projecao_ao_vivo(0, 20, 6, 12, 12, 25)[0] == pytest.approx(20 * 0.22 * 2.0)  # banco


def test_relogio_do_jogo_diz_quanto_falta_e_quando_acaba():
    j = Jogo("1", "2026-10-26", 2, "DEN", "LAL", tip=T0, estado="in", periodo=4, relogio=300)
    agora = T0 + timedelta(hours=1, minutes=50)
    assert j.restante_min(agora) == pytest.approx(5.0)
    import ecart
    ecart.tabelas.cache_clear()
    orig = ecart.tabelas
    try:
        ecart.tabelas = lambda: TABELA_ECART
        # 5 min de jogo, sem placar: entre 0 e 12 min na tabela de 0-5 pts
        assert j.fim_previsto(agora) == agora + timedelta(minutes=37 * 5 / 12)
        j.pontos_casa, j.pontos_fora = 100, 80          # blowout anda mais rapido
        assert j.fim_previsto(agora) < agora + timedelta(minutes=37 * 5 / 12)
        assert j.fim_previsto(agora, p90=True) > j.fim_previsto(agora)
    finally:
        ecart.tabelas = orig
    # sem relogio da ESPN: pelo tempo desde o tip-off
    j2 = Jogo("2", "2026-10-26", 2, "DEN", "LAL", tip=T0)
    assert j2.restante_min(T0 + timedelta(minutes=67, seconds=30)) == pytest.approx(24.0)


def test_situacao_do_jogo():
    j = Jogo("1", "2026-10-26", 2, "DEN", "LAL", tip=T0, estado="in", periodo=4, relogio=300,
             pontos_casa=101, pontos_fora=98)
    agora = T0 + timedelta(hours=2)
    assert j.situacao("LAL", agora) == "🔥 pau a pau · LAL perde por 3 (98-101)"
    j.pontos_fora = 84
    assert j.situacao("DEN", agora).startswith("💤 blowout · DEN vence por 17")
    j.periodo, j.pontos_fora = 2, 92          # 9 no 2º quarto
    assert j.situacao("DEN", agora).startswith("normal")
    assert Jogo("2", "2026-10-26", 2, "DEN", "LAL", tip=T0).situacao("DEN", agora) is None


def test_sobrenome_pula_sufixo():
    from run_escalacao import sobrenome
    assert sobrenome("Darius Acuff Jr.") == "Acuff"
    assert sobrenome("Gary Trent Jr. II") == "Trent"
    assert sobrenome("Derik Queen") == "Queen"


# -- modelo ------------------------------------------------------------------
def _jogos(mins, fp_por_min=1.0):
    return [SimpleNamespace(min=m, fp=m * fp_por_min, data=f"2025-11-{k + 1:02d}", team="X")
            for k, m in enumerate(mins)]


def test_ganho_de_minutos_persiste_parcialmente():
    P = carregar_params()
    js = _jogos([20] * 15 + [30] * 5)
    r = prever_de_log(js, P, "organico")
    assert 20 < r["min"] < 30
    volta = prever_de_log(js, P, "lesao_volta")
    assert volta["min"] <= r["min"] + 1e-9


def test_prior_no_comeco_da_temporada():
    P = carregar_params()
    r = prever_de_log(_jogos([10] * 3), P, "organico", prior_min=30, prior_taxa=1.0)
    assert r["min"] > 20


def test_saude_conta_desde_o_comeco_da_temporada_e_lesao_atual_pesa():
    from dados import Jogo
    from valor import disponibilidade, saude, semanas_temporada
    datas = [f"2025-11-{d:02d}" for d in (3, 10, 17, 24)] + ["2025-12-01", "2025-12-08"]
    liga = {"x": [Jogo(d, "", "", "", 0, 30, {}) for d in datas]}
    semanas = semanas_temporada(liga)
    voltou_tarde = [Jogo(d, "", "", "", 0, 30, {}) for d in datas[3:]]
    assert disponibilidade(voltou_tarde, semanas) == pytest.approx(0.5)
    assert disponibilidade([], semanas) == 0.0          # temporada inteira fora
    assert saude(0.0, None) < saude(1.0, None)
    assert saude(1.0, None) - saude(0.5, None) < 0.1    # historico pesa pouco
    assert saude(1.0, "Out") < saude(0.0, None)         # lesao atual pesa mais
    assert saude(1.0, "Out", fora=0.1) > saude(1.0, "Out")  # prazo curto pesa pouco


def test_controle_de_carga_conta_b2b_so_nas_semanas_ativas():
    from dados import Jogo as J, contagem_carga, taxa_carga
    datas = ["2025-11-03", "2025-11-04", "2025-11-06"]          # 04 e b2b
    L = {"todo": [J(d, "T", "", "", 0, 30, {}) for d in datas],
         "poupa": [J(d, "T", "", "", 0, 30, {}) for d in ("2025-11-03", "2025-11-06")]}
    c = contagem_carga(L)
    assert c["todo"] == [2, 2, 1, 1] and c["poupa"] == [2, 2, 1, 0]
    embiid = [60, 45, 12, 3]
    assert taxa_carga(embiid, True) < taxa_carga(embiid, False) < taxa_carga(None, False)


def test_prazo_de_volta_da_espn():
    from modelo import P_VOLTA, Modelo
    m = Modelo({}, {}, {}, {}, {"1": {"team": "T", "injury_status": "Out"}},
               P={"p_falta": {}}, lesoes={"1": {"retorno": "2026-11-10"}}, hoje="2026-11-01")
    jogo = lambda d: SimpleNamespace(data=d)
    assert m.p_jogar("1", jogo("2026-11-08")) == 0.0
    assert m.p_jogar("1", jogo("2026-11-12")) == pytest.approx(P_VOLTA * m.carga("1", jogo("2026-11-12")))
    m.hoje = "2026-11-15"     # prazo passou e ele segue Out: vale o status
    assert m.p_jogar("1", jogo("2026-11-16")) == 0.0


# -- agenda ------------------------------------------------------------------
def test_status_da_espn_nao_vale_antes_do_tip():
    j = Jogo("1", "2026-10-26", 2, "DEN", "LAL", tip=T0, estado="post")
    assert not j.comecou(T0 - timedelta(hours=1))
    assert not j.acabou(T0 + timedelta(minutes=30))
    assert j.acabou(T0 + timedelta(hours=2))


# -- leitura de trava (semana.py) ------------------------------------------
@pytest.fixture(autouse=True)
def _enquete_isolada(monkeypatch, tmp_path):
    # semana.estado le e grava a enquete e a escalacao: nunca no cache de verdade
    import enquete
    import semana
    monkeypatch.setattr(enquete, "ARQ", tmp_path / "enquete.json")
    monkeypatch.setattr(semana, "ESCALACOES", tmp_path / "escalacoes.json")


def _ctx_falso(starters_points, agora):
    import semana
    jogos = {
        "a": [Jogo("1", "2026-10-26", 2, "DEN", "X", tip=T0),
              Jogo("2", "2026-10-28", 2, "DEN", "X", tip=T0 + timedelta(days=2))],
        "b": [Jogo("3", "2026-10-26", 2, "LAL", "X", tip=T0),
              Jogo("4", "2026-10-29", 2, "LAL", "X", tip=T0 + timedelta(days=3))],
    }
    time = {"a": "DEN", "b": "LAL"}
    logs = {"a": [SimpleNamespace(data="2026-10-26", fp=30.0)],
            "b": [SimpleNamespace(data="2026-10-26", fp=12.0)]}
    sl = SimpleNamespace(
        my_roster=lambda: {"roster_id": 1, "players": ["a", "b"], "starters": ["a", "b"]},
        roster_positions=lambda: ["PG", "C", "BN"],
        matchups=lambda w: [{"roster_id": 1, "starters": ["a", "b"],
                             "starters_points": starters_points}])
    ctx = SimpleNamespace(
        agora=agora, week=2, sl=sl, logs=logs, warnings=[],
        posicoes=lambda p: ["PG", "C"], team=lambda p: time[p],
        agenda=SimpleNamespace(jogos_do_time=lambda t, w: jogos["a" if t == "DEN" else "b"]))
    return semana, ctx


def test_placar_do_ultimo_jogo_sem_voto_e_pendente(monkeypatch):
    # semana 1 de 2026: o Sleeper mostra o placar do ultimo jogo travado ou nao
    semana, ctx = _ctx_falso([30.0, 0.0], T0 + timedelta(hours=4))
    monkeypatch.setattr(semana, "respostas", lambda: {})
    est = semana.estado(ctx)
    assert est.travados == {} and est.abertos == [0, 1]
    assert est.pendentes == {0: ("a", 30.0, "2026-10-26")}


def test_enquete_confirma_ou_derruba_a_trava(monkeypatch):
    semana, ctx = _ctx_falso([30.0, 12.0], T0 + timedelta(hours=4))
    monkeypatch.setattr(semana, "respostas",
                        lambda: {"2:a:2026-10-26": True, "2:b:2026-10-26": False})
    est = semana.estado(ctx)
    assert est.travados == {0: ("a", 30.0)} and est.abertos == [1]
    assert est.pendentes == {}


def test_placar_velho_depois_do_proximo_jogo_prova_a_trava(monkeypatch):
    # o jogo de 28/10 do "a" ja comecou e o slot segue com o placar de 26/10
    semana, ctx = _ctx_falso([30.0, 0.0], T0 + timedelta(days=2, hours=1))
    monkeypatch.setattr(semana, "respostas", lambda: {})
    est = semana.estado(ctx)
    assert est.travados == {0: ("a", 30.0)} and est.pendentes == {}


def test_placar_ao_vivo_nao_e_trava(monkeypatch):
    # jogo em andamento: o placar nao bate com jogo ENCERRADO
    semana, ctx = _ctx_falso([0.0, 7.5], T0 + timedelta(hours=1))
    monkeypatch.setattr(semana, "respostas", lambda: {})
    assert semana.estado(ctx).abertos == [0, 1]


def test_voto_de_travado_vale_a_semana_inteira(monkeypatch):
    # votou que travou o "a" no jogo de 26/10; de madrugada, depois do jogo
    # de 28/10, o confronto mostra o placar novo: continua travado, sem enquete
    semana, ctx = _ctx_falso([25.0, 0.0], T0 + timedelta(days=2, hours=4))
    ctx.logs["a"].append(SimpleNamespace(data="2026-10-28", fp=25.0))
    monkeypatch.setattr(semana, "respostas", lambda: {"2:a:2026-10-26": True})
    est = semana.estado(ctx)
    assert est.travados == {0: ("a", 30.0)} and est.pendentes == {}


def test_nao_da_enquete_vale_mais_que_o_placar(monkeypatch):
    # KAT, 25/10/2026: o slot mostrou o placar de um jogo em que voce disse
    # que ele nao travou
    semana, ctx = _ctx_falso([30.0, 0.0], T0 + timedelta(days=2, hours=4))
    monkeypatch.setattr(semana, "respostas", lambda: {"2:a:2026-10-26": False})
    est = semana.estado(ctx)
    assert est.travados == {} and est.pendentes == {}


def test_quem_saiu_da_escalacao_nao_travou(monkeypatch):
    semana, ctx = _ctx_falso([30.0, 0.0], T0 + timedelta(days=2, hours=4))
    monkeypatch.setattr(semana, "respostas", lambda: {})
    # depois do jogo de 26/10 o "a" foi pro banco; agora voltou
    semana.registrar_escalacao(2, ["b"], T0 + timedelta(hours=5))
    assert semana.estado(ctx).travados == {}


def test_quem_nao_jogou_escalado_nao_e_pendente(monkeypatch):
    # o "a" jogou 26/10 no banco e foi posto no slot de noite
    semana, ctx = _ctx_falso([30.0, 0.0], T0 + timedelta(hours=4))
    monkeypatch.setattr(semana, "respostas", lambda: {})
    semana.registrar_escalacao(2, ["b"], T0 - timedelta(hours=1))
    semana.registrar_escalacao(2, ["b"], T0 + timedelta(hours=1))
    est = semana.estado(ctx)
    assert est.travados == {} and est.pendentes == {}
    # escalado o jogo todo: pendente, como sempre
    semana, ctx = _ctx_falso([30.0, 0.0], T0 + timedelta(hours=4))
    monkeypatch.setattr(semana, "ESCALACOES", semana.ESCALACOES.with_name("outra.json"))
    semana.registrar_escalacao(2, ["a", "b"], T0 + timedelta(hours=1))
    assert semana.estado(ctx).pendentes == {0: ("a", 30.0, "2026-10-26")}


def test_enquete_da_noite_inclui_quem_o_placar_ainda_nao_mostra(monkeypatch):
    # 07/11/2026: o placar do slot aparece jogador por jogador de madrugada,
    # e cada um ganhava uma enquete. O "b" jogou escalado, o slot dele ainda
    # mostra 0: entra na mesma enquete que o "a"
    import run_escalacao
    semana, ctx = _ctx_falso([30.0, 0.0], T0 + timedelta(hours=4))
    ctx.logs["b"][0].fp = 12.0
    monkeypatch.setattr(semana, "respostas", lambda: {})
    est = semana.estado(ctx)
    assert est.pendentes == {0: ("a", 30.0, "2026-10-26")}
    assert run_escalacao.talvez_travados(ctx, est, "2026-10-26") == {
        0: ("a", 30.0, "2026-10-26"), 1: ("b", 12.0, "2026-10-26")}
    # quem foi pro banco depois do jogo nao travou: fica fora
    semana.registrar_escalacao(2, ["a"], T0 + timedelta(hours=5))
    est = semana.estado(ctx)
    assert 1 not in run_escalacao.talvez_travados(ctx, est, "2026-10-26")


def test_uma_enquete_por_noite(monkeypatch):
    import enquete
    post = SimpleNamespace(ok=True, json=lambda: {"result": {"poll": {"id": "P9"}}})
    monkeypatch.setattr(enquete.requests, "post", lambda *a, **k: post)
    cfg = {"telegram": {"bot_token": "t", "chat_id": "c"}}
    assert not enquete.noite_perguntada("2:2026-11-07")
    assert enquete.enviar(cfg, "?", [("2:a:2026-11-07", "A · PG · 20 pts")], noite="2:2026-11-07")
    assert enquete.noite_perguntada("2:2026-11-07")
    assert not enquete.noite_perguntada("2:2026-11-08")


ELENCO_TXT = {"q": ("Derik Queen", [("2026-11-02", 15.0), ("2026-11-05", 20.5)]),
              "w": ("Caleb Wilson", [("2026-11-04", 11.5)]),
              "m": ("Tyrese Maxey", [("2026-11-03", 31.0), ("2026-11-07", 28.0)]),
              "n": ("Nickeil Alexander-Walker", [("2026-11-06", 19.0)])}


def _texto(txt, hoje=date(2026, 11, 7)):
    import enquete
    d = {"enquetes": {}, "respostas": {}}
    feitos, faltou = enquete._por_texto(d, txt, ELENCO_TXT, 2, hoje)
    return [(c, t) for c, _, t, *_ in feitos], faltou


def test_mensagem_dias_depois_acha_o_jogo():
    # 09/11/2026: "travei o Fulano ha 2 dias com 20" e o bot nao entendia
    assert _texto("Travei o Queen há 2 dias, com 20 pontos") == ([("2:q:2026-11-05", True)], [])
    assert _texto("eu travei o queen com 20") == ([("2:q:2026-11-05", True)], [])
    assert _texto("travei maxey terça") == ([("2:m:2026-11-03", True)], [])
    assert _texto("travei Maxey 03/11") == ([("2:m:2026-11-03", True)], [])
    assert _texto("o maxey eu travei ontem", date(2026, 11, 8)) == ([("2:m:2026-11-07", True)], [])
    # sem dia nem placar: o ultimo jogo da semana
    assert _texto("travei maxey") == ([("2:m:2026-11-07", True)], [])
    # erro de digitacao e pedaco do sobrenome
    assert _texto("travei quen e alexander") == (
        [("2:q:2026-11-05", True), ("2:n:2026-11-06", True)], [])
    # dois verbos na mesma mensagem
    assert _texto("travei Queen com 15, não travei Wilson") == (
        [("2:q:2026-11-02", True), ("2:w:2026-11-04", False)], [])


def test_mensagem_que_nao_bate_explica():
    feitos, faltou = _texto("travei Queen com 30")
    assert feitos == [] and "não fez 30,0" in faltou[0]
    feitos, faltou = _texto("travei Wilson sábado")
    assert feitos == [] and "não jogou" in faltou[0]
    feitos, faltou = _texto("travei o Fulano")
    assert feitos == [] and faltou == ["o fulano"]
    import enquete
    assert enquete._por_texto({"enquetes": {}}, "bom dia", ELENCO_TXT, 2) is None


def test_travar_um_jogo_abre_os_outros_dele(monkeypatch, tmp_path):
    import enquete
    monkeypatch.setattr(enquete, "ARQ", tmp_path / "e.json")
    enquete._gravar({"enquetes": {}, "respostas": {"2:q:2026-11-02": True}})
    ups = {"ok": True, "result": [{"update_id": 3, "message": {
        "chat": {"id": 42}, "date": 1762560000, "text": "travei queen com 20,5"}}]}
    monkeypatch.setattr(enquete.requests, "get",
                        lambda *a, **k: SimpleNamespace(ok=True, json=lambda: ups))
    enquete.sincronizar({"telegram": {"bot_token": "t", "chat_id": "42"}},
                        elenco=ELENCO_TXT, semana=2)
    assert enquete.travados_semana(2) == {"q": "2026-11-05"}


def test_prorrogacao_nao_vira_minuto_novo():
    from dados import Jogo as JogoLog
    from modelo import prever_de_log
    P = {"beta_min": {"organico": 0.6}, "beta_eficiencia": 0.0,
         "k_prior_jogos": 8, "k_prior_minutos": 250.0}
    normal = [JogoLog(f"2026-10-{d:02d}", "X", "Y", "", 24.0, 30.0) for d in range(1, 11)]
    # os dois ultimos com uma prorrogacao (265 minutos do time): 33 minutos
    # jogados sao os mesmos 30 em 48
    ot = normal[:8] + [JogoLog(f"2026-10-{d:02d}", "X", "Y", "", 26.4, 33.125, ot=265 / 240)
                       for d in (9, 10)]
    assert abs(prever_de_log(ot, P)["min"] - prever_de_log(normal, P)["min"]) < 1e-6


def test_log_le_a_prorrogacao_da_linha_do_time():
    import dados
    linhas = [{"player_id": "TEAM_DEN", "date": "2026-10-26", "team": "DEN", "stats": {"sp": 265 * 60}},
              {"player_id": "1", "date": "2026-10-26", "team": "DEN", "opponent": "LAL",
               "game_id": "g", "stats": {"sp": 40 * 60, "pts": 30}},
              {"player_id": "2", "date": "2026-10-26", "team": "LAL", "opponent": "DEN",
               "game_id": "g", "stats": {"sp": 30 * 60, "pts": 10}}]
    sl = SimpleNamespace(linhas=lambda *a: linhas)
    L = dados.logs(sl, 2026, {"pts": 1.0}, semanas=[1])
    assert L["1"][0].ot == 265 / 240 and abs(L["1"][0].min_reg - 40 * 240 / 265) < 1e-9
    assert L["2"][0].ot == 1.0           # sem linha do LAL: tempo normal


def test_subida_com_titular_machucado_ainda_fora_nao_e_ganho_proprio():
    # o "s" (rotacao, 30 min) jogou os 5 primeiros e se machucou; segue fora,
    # com status. Antes ele sumia da conta depois do ultimo jogo e a subida
    # do "r" virava "ganho proprio"
    from dados import Jogo as JogoLog
    from modelo import Modelo
    datas = [f"2026-10-{d:02d}" for d in range(1, 13)]
    r = [JogoLog(d, "X", "Y", "", 20.0 if k < 7 else 30.0, 20.0 if k < 7 else 30.0)
         for k, d in enumerate(datas)]
    s = [JogoLog(d, "X", "Y", "", 30.0, 30.0) for d in datas[:7]]
    pool = {"r": {"team": "X"}, "s": {"team": "X", "injury_status": "Out", "last_name": "Silva"}}
    m = Modelo({"r": r, "s": s}, {}, {}, {}, pool)
    causa, quem = m.explica("r")
    assert causa == "lesao_segue" and quem == [("s", True)]
    assert "Silva segue fora" in m.tendencia("r")
    # sem status (perdeu a vaga e nao voltou): o ganho e dele
    pool["s"]["injury_status"] = None
    assert Modelo({"r": r, "s": s}, {}, {}, {}, pool).causa("r") == "organico"


def test_escalacao_mexe_o_minimo():
    from lockin import _menos_mexidas
    slots = ["SG", "G", "UTIL"]
    pos = {"naw": ["PG", "SG"], "gid": ["PG", "SG"], "cas": ["SG"]}
    atual = ["cas", "gid", "naw"]          # Castle nao joga hoje
    otimo = {0: "naw", 1: "gid", 2: None}  # o otimo tira o NAW do UTIL pro SG
    otimo = {i: p for i, p in otimo.items() if p}
    g = lambda p, i: {(("naw"), 0): 3.0, ("naw", 2): 2.5}.get((p, i), 1.0)
    calmo = _menos_mexidas(slots, otimo, {}, atual, lambda p: pos[p], g, remanejar=2.0)
    assert calmo == {1: "gid", 2: "naw"}
    # ganho grande compensa remanejar
    assert _menos_mexidas(slots, otimo, {}, atual, lambda p: pos[p], g, remanejar=0.1) == otimo


def test_voto_da_enquete_vira_resposta(monkeypatch, tmp_path):
    import enquete
    monkeypatch.setattr(enquete, "ARQ", tmp_path / "e.json")
    enquete._gravar({"enquetes": {"P1": {"chaves": ["1:a:d", "1:b:d"], "votos": None}},
                     "respostas": {}})
    ups = {"ok": True, "result": [{"update_id": 1, "poll_answer": {"poll_id": "P1", "option_ids": [1]}}]}
    monkeypatch.setattr(enquete.requests, "get",
                        lambda *a, **k: SimpleNamespace(ok=True, json=lambda: ups))
    enquete.sincronizar({"telegram": {"bot_token": "t", "chat_id": "c"}})
    assert enquete.respostas() == {"1:a:d": False, "1:b:d": True}
    # "nenhum desses" (a ultima opcao): todos abertos
    ups["result"].append({"update_id": 2, "poll_answer": {"poll_id": "P1", "option_ids": [2]}})
    enquete.sincronizar({"telegram": {"bot_token": "t", "chat_id": "c"}})
    assert enquete.respostas() == {"1:a:d": False, "1:b:d": False}
    # o Telegram devolve so o voto velho (24/10/2026): nao desfaz o novo
    ups["result"] = ups["result"][:1]
    enquete.sincronizar({"telegram": {"bot_token": "t", "chat_id": "c"}})
    assert enquete.respostas() == {"1:a:d": False, "1:b:d": False}


def test_nao_travei_desfaz_a_semana(monkeypatch, tmp_path):
    import enquete
    monkeypatch.setattr(enquete, "ARQ", tmp_path / "e.json")
    enquete._gravar({"enquetes": {"P1": {"chaves": ["1:a:d2"], "votos": None,
                                         "textos": ["Derik Queen · PF · 20,0 pts"]}},
                     "respostas": {"1:a:d1": True}})
    assert enquete.travados_semana(1) == {"a": "d1"}
    ups = {"ok": True, "result": [{"update_id": 9, "message": {"chat": {"id": 42},
                                                               "text": "nao travei queen"}}]}
    monkeypatch.setattr(enquete.requests, "get",
                        lambda *a, **k: SimpleNamespace(ok=True, json=lambda: ups))
    enquete.sincronizar({"telegram": {"bot_token": "t", "chat_id": "42"}})
    assert enquete.travados_semana(1) == {}


def test_mensagem_corrige_a_enquete(monkeypatch, tmp_path):
    import enquete
    monkeypatch.setattr(enquete, "ARQ", tmp_path / "e.json")
    enquete._gravar({"enquetes": {"P1": {
        "chaves": ["1:a:d", "1:b:d"], "votos": [0],
        "textos": ["Derik Queen · PF · 20,0 pts", "Caleb Wilson · F · 11,5 pts"]}},
        "respostas": {"1:a:d": True, "1:b:d": False}})
    msg = lambda uid, txt: {"update_id": uid, "message": {"chat": {"id": 42}, "text": txt}}
    ups = {"ok": True, "result": [msg(5, "não travei Queen"), msg(6, "Travei wilson")]}
    monkeypatch.setattr(enquete.requests, "get",
                        lambda *a, **k: SimpleNamespace(ok=True, json=lambda: ups))
    cfg = {"telegram": {"bot_token": "t", "chat_id": "42"}}
    assert enquete.sincronizar(cfg) == [("Derik Queen", False), ("Caleb Wilson", True)]
    assert enquete.respostas() == {"1:a:d": False, "1:b:d": True}
    # mensagem ja lida nao volta a valer
    assert enquete.sincronizar(cfg) == []


# -- draft -------------------------------------------------------------------
def test_ritmo_do_draft_desconta_a_pausa_da_noite():
    from run_draft import minutos_pausados, ritmo
    ini = datetime(2026, 10, 14, 11, 0, tzinfo=timezone.utc)        # 8h BRT
    agora = datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc)      # dia seguinte, 9h BRT
    pausa = (60, 660)                                               # 22h-8h BRT
    assert minutos_pausados(pausa, ini, agora) == 600
    d = {"quando": ini, "pausa": pausa}
    # 25h no relogio, 15h de draft de verdade, 300 picks: 3 min por pick
    assert ritmo(d, 300, agora) == pytest.approx(3.0)
    assert ritmo({"quando": ini}, 300, agora) == pytest.approx(5.0)


def test_troca_so_passa_quando_os_dois_lados_aguentam():
    from trocas import buscar, melhores, valor_time
    pos = {"a": ["C"], "b": ["C"], "x": ["PG"], "y": ["PG"], "z": ["C"]}.get
    slots = ["PG", "C"]
    v = {"a": 30, "b": 10, "x": 5, "y": 25, "z": 12}
    elencos = {1: ["a", "b", "x"], 2: ["y", "z"]}
    assert valor_time(slots, elencos[1], v, pos) == 35        # banco vale zero
    achadas, testadas = buscar(slots, elencos, 1, v, pos, 2.0, 1.0)
    assert testadas == 3 * 2 + 3 * 2 + 3 * 1                  # 1x1, 2x1, 1x2
    # x pelo y me da +20, mas o titular deles cai de 37 pra 17: nao passa
    assert not any(t["manda"] == ["x"] and t["recebe"] == ["y"] for t in achadas)
    assert all(t["deles"] >= -1.0 and t["ganho"] >= 2.0 for t in achadas)
    tops = melhores([{"rid": 2, "ganho": 5, "deles": 0}, {"rid": 2, "ganho": 9, "deles": 0},
                     {"rid": 3, "ganho": 4, "deles": 1}], 3)
    assert [(t["rid"], t["ganho"]) for t in tops] == [(2, 9), (3, 4)]  # uma por time
    # o "nunca trocar" fica no titular mas nao sai
    a2, _ = buscar(slots, elencos, 1, v, pos, float("-inf"), float("inf"), frozenset({"a"}))
    assert a2 and all("a" not in t["manda"] for t in a2)


def test_troca_ja_sugerida_nao_volta_no_meio_da_semana(monkeypatch, tmp_path):
    import run_dia
    from contexte import marcar_avisado
    from trocas import chave_proposta
    velha = {"rid": 2, "manda": ["b", "a"], "recebe": ["y"]}
    nova = {"rid": 3, "manda": ["x"], "recebe": ["z"]}
    monkeypatch.setattr(run_dia, "AVISOS_TROCAS", tmp_path / "t.json")
    monkeypatch.setattr(run_dia, "calcular_trocas", lambda ctx: ([velha, nova], 0, 10))
    monkeypatch.setattr(run_dia, "linhas_trocas",
                        lambda ctx, tops, semanas, rotulo: [rotulo] if tops else [])
    marcar_avisado(tmp_path / "t.json", chave_proposta(dict(velha, manda=["a", "b"])))
    dia = {"w": "1"}
    ctx = SimpleNamespace(cfg={"trocas": {"dia_semana": 1}}, agora=None, week=1,
                          warnings=[], hora=lambda t, f: dia["w"],
                          sl=SimpleNamespace(settings=lambda: {"trade_deadline": 15}))
    L, ks = run_dia.trocas_da_semana(ctx)                       # segunda: a lista inteira
    assert L == ["Trocas"] and len(ks) == 2
    dia["w"] = "3"
    L, ks = run_dia.trocas_da_semana(ctx)                       # quarta: so a nova
    assert L == ["Troca nova"] and ks == [chave_proposta(nova)]
    marcar_avisado(tmp_path / "t.json", ks[0])
    assert run_dia.trocas_da_semana(ctx) == ([], [])            # nada novo: silencio
    ctx.cfg["trocas"]["novidades"] = False
    monkeypatch.setattr(run_dia, "calcular_trocas", lambda ctx: 1 / 0)
    assert run_dia.trocas_da_semana(ctx) == ([], [])            # desligado: nem calcula


def test_horario_guardado_vale_quando_a_espn_cai(monkeypatch, tmp_path):
    import json
    import requests
    import clients
    monkeypatch.setattr(clients, "CACHE", tmp_path)
    velho = [{"tip": "2026-10-22T02:00Z", "home": "LAL", "away": "GS",
              "state": "in", "completed": False}]
    (tmp_path / "espn_2026-10-21.json").write_text(json.dumps(velho), encoding="utf-8")

    def cai(url, *a, **k):
        raise requests.ConnectionError("fora do ar")
    monkeypatch.setattr(clients, "_get_json", cai)
    out = clients.espn_dia("2026-10-21", 0.0)                  # ttl 0: tenta baixar
    assert out[0]["tip"] == "2026-10-22T02:00Z"
    assert out[0]["state"] == ""                               # status velho nao vale
    with pytest.raises(requests.RequestException):
        clients.espn_dia("2026-10-23", 0.0)                    # nada guardado: erro


def test_elenco_cheio_dispensa_o_pior_do_banco():
    from trocas import cortar_excesso
    pos = {"a": ["PG"], "b": ["C"], "c": ["C"], "d": ["C"], "n": ["PG"]}.get
    v = {"a": 30, "b": 20, "c": 8, "d": 3, "n": 1}
    el, sai = cortar_excesso(["a", "b", "c", "d", "n"], 4, set(), v, ["PG", "C"], pos,
                             frozenset({"n"}))
    assert sai == "d" and "n" in el                             # quem chegou fica
    el, sai = cortar_excesso(["a", "b", "c", "d"], 4, set(), v, ["PG", "C"], pos)
    assert sai is None                                          # cabe: ninguem sai
    el, sai = cortar_excesso(["a", "b", "c", "d", "n"], 4, {"d"}, v, ["PG", "C"], pos)
    assert sai is None                                          # IR nao ocupa vaga


def test_projecao_corrigida_por_anos_de_liga():
    from valor import projecao_ajustada
    J = SimpleNamespace
    ant = [J(data="2025-12-01", fp=30.0)] * 25
    assert projecao_ajustada(12.0, 0, []) == pytest.approx(12 * 1.132)     # novato de baixo: sobe
    assert projecao_ajustada(20.0, 0, []) == 20.0                          # escolha alta: sem vies
    assert projecao_ajustada(20.0, 1, ant) == pytest.approx(20 * 0.937)    # 2o ano bom: salto menor
    assert projecao_ajustada(15.0, 1, ant) == 15.0
    assert projecao_ajustada(20.0, 5, ant) == pytest.approx(0.65 * 20 * 0.981 + 0.35 * 30)
    assert projecao_ajustada(20.0, 5, ant[:10]) == pytest.approx(20 * 0.981)  # poucos jogos
    assert projecao_ajustada(20.0, 5, ant[:10], time_novo=True) == pytest.approx(20 * 0.981 * 0.955)
    assert projecao_ajustada(20.0, 5, ant[:10], pivo=True) == pytest.approx(20 * 0.981 * 0.955)
    assert projecao_ajustada(26.0, 5, ant[:10], pivo=True) == pytest.approx(26 * 0.981)
    assert projecao_ajustada(20.0, 5, ant[:10], tend=-6) == pytest.approx(20 * 0.981 * 0.935)
    assert projecao_ajustada(20.0, 5, ant[:10], tend=5) == pytest.approx(20 * 0.981 * 1.034)


def test_vor_conta_que_o_fiasco_se_corta():
    from valor import vor_com_corte
    assert vor_com_corte(40.0, 20.0, 5) == pytest.approx(20.0, abs=1e-3)   # craque: igual
    perto = vor_com_corte(21.0, 20.0, 5)
    assert perto > 1.0                                                     # opcao de estourar
    assert vor_com_corte(21.0, 20.0, 1) > perto                            # 2o ano oscila mais
    assert vor_com_corte(21.0, 20.0, 5, mu=12.0) > perto                    # projecao baixa oscila mais
    assert vor_com_corte(15.0, 20.0, 5) >= 0.0                             # abaixo: ~zero, nunca negativo


def test_saude_recalibrada_e_oscilacao_propria():
    from valor import saude, sd_proprio
    assert saude(1.0, None) == pytest.approx(0.874)
    assert saude(0.5, None) == pytest.approx(0.8345)
    assert saude(0.0, None) == pytest.approx(0.70)                  # ano inteiro fora
    J = SimpleNamespace
    calmo = [J(data="2025-12-01", fp=20.0 + (1 if k % 2 else -1)) for k in range(30)]
    sd_de = lambda m: 6.0
    assert sd_proprio(6.0, calmo, sd_de) < 6.0                      # quem oscila pouco, oscila menos
    assert sd_proprio(6.0, calmo[:10], sd_de) == 6.0                # poucos jogos: so a media


def test_previsao_do_fim_do_draft_pula_a_pausa_e_troca_o_tempo():
    from run_draft import avancar, em_pausa, previsao_fim
    pausa = (60, 660)                                   # 01:00-11:00 UTC
    t0 = datetime(2026, 10, 14, 23, 0, tzinfo=timezone.utc)
    assert em_pausa(pausa, datetime(2026, 10, 15, 5, 0, tzinfo=timezone.utc))
    assert not em_pausa(pausa, t0)
    # 3h de relogio ativo a partir das 23h: 2h ate 01h, pausa, 1h depois das 11h
    assert avancar(t0, 180, pausa) == datetime(2026, 10, 15, 12, 0, tzinfo=timezone.utc)
    d = {"teams": 2, "rounds": 3, "pausa": None, "ultimo_pick": t0, "quando": t0}
    # 2 feitos: picks 3 e 4 (rodada 2) a 60, picks 5 e 6 (rodada 3) a 30 = 180 min
    fim = previsao_fim(d, 2, t0, 60, 30, rodada_troca=3)
    assert fim == t0 + timedelta(minutes=180)
    # o pick da vez ja correu 20 min: sobram 40 dele
    assert previsao_fim(d, 2, t0 + timedelta(minutes=20), 60, 30, 3) == fim


def test_ritmo_por_rodada_divide_o_tempo_entre_anotacoes():
    from run_draft import ritmo_por_rodada
    t0 = datetime(2026, 10, 14, 12, 0, tzinfo=timezone.utc)
    obs = {0: t0, 2: t0 + timedelta(minutes=20), 4: t0 + timedelta(minutes=80)}
    r = ritmo_por_rodada(obs, 2, None)               # 2 times: rodada = 2 picks
    assert r == {1: pytest.approx(10.0), 2: pytest.approx(30.0)}
    # anotacao perdida no meio: o tempo se divide igual
    r = ritmo_por_rodada({0: t0, 4: t0 + timedelta(minutes=80)}, 2, None)
    assert r == {1: pytest.approx(20.0), 2: pytest.approx(20.0)}


def test_status_fora_em_qualquer_fonte_e_fora():
    from modelo import Modelo
    pool = {"1": {"injury_status": "Questionable"}, "2": {"injury_status": "Out"}, "3": {}}
    les = {"1": {"status": "Out"}, "2": {"status": "Day-To-Day"}, "3": {"status": "Day-To-Day"}}
    m = Modelo({}, {}, {}, {}, pool, P={"p_falta": {}}, lesoes=les)
    assert m.status("1") == "Out"           # a ESPN, mais fresca, ja diz Out
    assert m.status("2") == "Out"           # o Sleeper diz Out: vale
    assert m.status("3") == "DTD"


def test_chance_por_status_depende_da_minutagem():
    from modelo import Modelo
    J = SimpleNamespace
    logs = {"1": [J(min=35.0)] * 15, "2": [J(min=12.0)] * 15, "3": []}
    pool = {p: {"injury_status": "Questionable"} for p in logs}
    m = Modelo(logs, {}, {}, {}, pool, P={"p_falta": {}}, lesoes={})
    assert m.p_jogar("1") == 0.85           # estrela Questionable joga quase sempre
    assert m.p_jogar("2") == 0.57           # o do banco, nem tanto
    assert m.p_jogar("3") == 0.73           # sem minutagem: a media do status


def test_noticia_le_o_jogo_certo():
    from modelo import ler_noticia, noticia_do_jogo
    assert ler_noticia("Sengun (rest) isn't expected to play in Sunday's game") == "nao joga"
    assert ler_noticia("Brown (ankle) is expected to play Tuesday") == "joga"
    assert ler_noticia("Knueppel is a game-time decision for Friday") == "duvida"
    assert ler_noticia("Jones remains limited to non-contact work") is None
    J = SimpleNamespace
    terca = J(data="2026-10-27")                                      # terca-feira
    les = {"nota": "Allen won't play in Tuesday's game vs DAL", "data": "2026-10-27T18:00Z"}
    assert noticia_do_jogo(les, terca) == "nao joga"
    assert noticia_do_jogo(les, J(data="2026-10-29")) is None         # outro dia da semana
    velha = dict(les, data="2026-10-20T18:00Z")
    assert noticia_do_jogo(velha, terca) is None                      # noticia de outra semana


def test_horizonte_do_waiver_puxa_o_quente_pra_media():
    from modelo import Modelo
    # 10 jogos de 10 pts e os ultimos 5 de 22: o proximo jogo sobe bem mais
    # que as proximas 6 semanas (o salto recente some com o tempo)
    js = [SimpleNamespace(min=m, fp=f, data=f"2025-11-{k + 1:02d}", team="X")
          for k, (m, f) in enumerate([(20, 10)] * 10 + [(30, 22)] * 5)]
    datas = [f"2025-11-{k + 1:02d}" for k in range(25)]
    m = Modelo({"1": js}, {}, {}, {}, {"1": {"team": "X"}}, P=carregar_params(),
               datas_time={"X": datas}, hoje="2025-11-16")
    h = m.horizonte("1")
    assert h is not None and 10 < h < m.base("1")["mu"]
    # poucos jogos no time ou titular de verdade: fora da faixa medida
    curto = Modelo({"1": js[:4]}, {}, {}, {}, {"1": {"team": "X"}}, P=carregar_params(),
                   datas_time={"X": datas}, hoje="2025-11-05")
    assert curto.horizonte("1") is None
    estrela = [SimpleNamespace(min=36, fp=45, data=j.data, team="X") for j in js]
    m2 = Modelo({"1": estrela}, {}, {}, {}, {"1": {"team": "X"}}, P=carregar_params(),
                datas_time={"X": datas}, hoje="2025-11-16")
    assert m2.horizonte("1") is None


def test_horizonte_de_quem_volta_de_lesao_ignora_a_sequencia_de_faltas():
    # Caleb Wilson, 25/12/2026: fora desde 08/11, volta no dia seguinte, e o
    # horizonte caia pra um terco da media (o bot mandaria dispensar ele)
    from modelo import Modelo
    datas = [f"2025-11-{k + 1:02d}" for k in range(28)]

    def h(jogou, minutos=32, hoje="2025-11-21", **kw):
        js = [SimpleNamespace(min=minutos, fp=18, data=datas[k], team="X") for k in jogou]
        return Modelo({"1": js}, {}, {}, {}, {"1": dict({"team": "X"}, **kw.pop("pool", {}))},
                      P=carregar_params(), datas_time={"X": datas}, hoje=hoje, **kw).horizonte("1")

    inteiro = h(range(20))
    fora = range(9)                                     # perdeu os 11 ultimos
    assert h(fora) < inteiro / 2                        # sem sinal de volta: como era
    assert abs(h(fora, pool={"injury_status": "DTD"}) - inteiro) < 0.1
    assert abs(h(fora, lesoes={"1": {"retorno": "2025-11-22"}}) - inteiro) < 0.1
    # ja voltou e fez 3 jogos: a lesao segue fora da conta
    assert abs(h([*range(9), 17, 18, 19]) - inteiro) < 0.1
    # reserva de poucos minutos, ou faltas avulsas: nada muda
    assert h(fora, minutos=12, pool={"injury_status": "DTD"}) < inteiro / 2
    assert h([k for k in range(20) if k not in (12, 15, 16)]) < inteiro - 0.1


def test_minha_vez_com_reversao_na_terceira_rodada():
    from run_draft import minha_vez
    ctx = SimpleNamespace(sl=SimpleNamespace(user_id="u"))
    d = {"ordem": {"u": 10}, "teams": 12, "rounds": 12}
    assert minha_vez(ctx, d, 0)["picks"][:4] == [10, 15, 34, 39]          # snake puro
    # 3RR: a 3 repete o sentido da 2 (os picks de verdade da liga de 2026)
    v = minha_vez(ctx, dict(d, reversao=3), 93)
    assert v["picks"][:9] == [10, 15, 27, 46, 51, 70, 75, 94, 99]
    assert v["proximo"] == 94 and v["faltam"] == 0
