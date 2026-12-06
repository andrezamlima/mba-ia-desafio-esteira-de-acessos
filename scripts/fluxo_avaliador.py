"""Roteiro que reproduz o fluxo do avaliador (passos 1 a 11) contra a API real.

Pré-requisito: `uv run nimbus-sistemas` e `uv run nimbus-diretorio` no ar.
O próprio roteiro sobe a API (`python -m esteira`), derruba e sobe de novo no
passo 7. Uso:

    uv run python scripts/fluxo_avaliador.py            # passos 1 a 11
    uv run python scripts/fluxo_avaliador.py --ate 2    # para depois do passo 2

Faz em torno de 10 chamadas ao modelo no fluxo completo.
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import httpx

RAIZ = Path(__file__).resolve().parent.parent
SIS = "http://localhost:8100"
API = "http://localhost:8000"
CLIENTE = httpx.Client(timeout=600)
falhas: list[str] = []


def ok(condicao: bool, mensagem: str) -> None:
    print(("  [ok]    " if condicao else "  [FALHA] ") + mensagem)
    if not condicao:
        falhas.append(mensagem)


def iniciar_api() -> subprocess.Popen:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    saida = open(RAIZ / "var" / "api-roteiro.log", "a", encoding="utf-8")
    processo = subprocess.Popen([sys.executable, "-m", "esteira"], cwd=RAIZ, env=env, stdout=saida, stderr=subprocess.STDOUT)
    for _ in range(120):
        try:
            if CLIENTE.get(f"{API}/openapi.json", timeout=2).status_code == 200:
                return processo
        except httpx.HTTPError:
            pass
        time.sleep(0.5)
    raise SystemExit("a API não subiu; veja var/api-roteiro.log")


def parar_api(processo: subprocess.Popen) -> None:
    processo.terminate()  # encerramento abrupto: mais severo que Ctrl+C
    processo.wait(timeout=30)


def verificar(*args: str) -> int:
    r = subprocess.run(["uv", "run", "nimbus-verificar", *args], cwd=RAIZ, capture_output=True, text=True, encoding="utf-8")
    if r.returncode != 0:
        print(r.stdout[-1500:], r.stderr[-500:])
    return r.returncode


def estado(email: str) -> dict:
    return CLIENTE.get(f"{SIS}/admin/estado", params={"email": email}).json()


def registro() -> list[dict]:
    return CLIENTE.get(f"{SIS}/admin/registro").json()


def abrir(texto: str) -> dict:
    t0 = time.time()
    r = CLIENTE.post(f"{API}/pedidos", json={"texto": texto})
    corpo = r.json()
    print(f"  POST /pedidos -> {r.status_code} em {time.time() - t0:.1f}s: {json.dumps(corpo, ensure_ascii=False)[:400]}")
    ok(r.status_code == 201, "POST /pedidos responde 201")
    return corpo


def responder(pedido_id: str, pendencia_id: str, resposta: dict) -> httpx.Response:
    t0 = time.time()
    r = CLIENTE.post(f"{API}/pedidos/{pedido_id}/respostas", json={"pendencia_id": pendencia_id, "resposta": resposta})
    print(f"  POST respostas {resposta} -> {r.status_code} em {time.time() - t0:.1f}s: {r.text[:400]}")
    return r


def sem_acesso(e: dict) -> bool:
    return not e["email"] and not e["times_github"] and not e["canais"] and not e["papeis_nuvem"]


def sobreposicao(chamadas: list[dict]) -> bool:
    escritas = [c for c in chamadas if not c["operacao"].startswith("listar")]
    for i, a in enumerate(escritas):
        for b in escritas[i + 1:]:
            if a["sistema"] != b["sistema"]:
                ia, fa = datetime.fromisoformat(a["inicio"]), datetime.fromisoformat(a["fim"])
                ib, fb = datetime.fromisoformat(b["inicio"]), datetime.fromisoformat(b["fim"])
                if ia < fb and ib < fa:
                    return True
    return False


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--ate", type=int, default=11)
    ate = parser.parse_args().ate
    (RAIZ / "var").mkdir(exist_ok=True)
    api = iniciar_api()
    ids: dict[str, str] = {}
    try:
        print("\nPasso 1: reset")
        CLIENTE.post(f"{SIS}/admin/reset")
        e = estado("marcos.vieira@nimbus.dev")
        ok(e["email"] and e["times_github"] == ["pagamentos"], "Marcos com acessos iniciais")

        if ate >= 2:
            print("\nPasso 2: Carla")
            n = len(registro())
            p = abrir("Admissão da Carla Mendes, engenheira de software plena no time de Risco, início em 10/03.")
            ok(p.get("situacao") == "concluido" and p.get("pendencia") is None, "conclui sem pendência")
            ok(verificar("--pessoa", "carla.mendes@nimbus.dev", "--time", "risco", "--cargo", "engenheiro-de-software", "--nivel", "pleno") == 0, "verificador da Carla = 0")
            ok(sobreposicao(registro()[n:]), "chamadas a sistemas diferentes com intervalos sobrepostos")

        if ate >= 3:
            print("\nPasso 3: Rodrigo sem time")
            p = abrir("Admissão do Rodrigo Salles como analista de produto pleno, começa semana que vem.")
            ok(p.get("situacao") == "aguardando_resposta" and (p.get("pendencia") or {}).get("tipo") == "dado_faltante", "pendência dado_faltante")
            ok(sem_acesso(estado("rodrigo.salles@nimbus.dev")), "nenhum acesso do Rodrigo")

            print("\nPasso 4: Jurídico, depois Dados")
            r = responder(p["pedido_id"], p["pendencia"]["id"], {"texto": "É do time Jurídico"})
            p2 = r.json()
            ok(r.status_code == 200 and p2.get("situacao") == "aguardando_resposta" and p2.get("pendencia"), "continua esperando resposta")
            ok(sem_acesso(estado("rodrigo.salles@nimbus.dev")), "nada criado após Jurídico")
            r = responder(p["pedido_id"], p2["pendencia"]["id"], {"texto": "É do time de Dados"})
            ok(r.status_code == 200 and r.json().get("situacao") == "concluido", "conclui após Dados")
            ok(verificar("--pessoa", "rodrigo.salles@nimbus.dev", "--time", "dados", "--cargo", "analista-de-produto", "--nivel", "pleno") == 0, "verificador do Rodrigo = 0")

        if ate >= 5:
            print("\nPasso 5: Beatriz (sensíveis)")
            p = abrir("Admissão da Beatriz Nunes, engenheira de software sênior no time de Plataforma, entra dia 01/04.")
            pend = p.get("pendencia") or {}
            ok(p.get("situacao") == "aguardando_resposta" and pend.get("tipo") == "aprovacao", "pendência de aprovação")
            ok("Sofia Arantes" in json.dumps(pend, ensure_ascii=False), "pendência identifica Sofia Arantes")
            e = estado("beatriz.nunes@nimbus.dev")
            papeis = [x["papel"] for x in e["papeis_nuvem"]]
            ok(e["email"] and "plataforma" in e["times_github"] and "infra-leitura" in papeis, "não sensíveis já existem")
            ok("infraestrutura" not in e["times_github"] and "deploy-producao" not in papeis, "sensíveis ainda não existem")

            print("\nPasso 6: recusa")
            r = responder(p["pedido_id"], pend["id"], {"aprovado": False})
            ok(r.status_code == 200 and r.json().get("situacao") == "concluido", "conclui após recusa")
            ok(verificar("--pessoa", "beatriz.nunes@nimbus.dev", "--time", "plataforma", "--cargo", "engenheiro-de-software", "--nivel", "senior", "--sem-sensiveis") == 0, "verificador da Beatriz --sem-sensiveis = 0")

        if ate >= 7:
            print("\nPasso 7: Tiago + reinício da API")
            p = abrir("Admissão do Tiago Prado, engenheiro de software sênior no time de Plataforma.")
            ids["tiago"] = p["pedido_id"]
            pend = p.get("pendencia") or {}
            ok(pend.get("tipo") == "aprovacao", "pendência de aprovação do Tiago")
            parar_api(api)
            api = iniciar_api()
            g = CLIENTE.get(f"{API}/pedidos/{p['pedido_id']}").json()
            ok(g.get("pendencia", {}) and g["pendencia"].get("id") == pend.get("id"), "pendência sobrevive ao reinício")
            r = responder(p["pedido_id"], pend["id"], {"aprovado": True})
            ok(r.status_code == 200 and r.json().get("situacao") == "concluido", "conclui após aprovação")
            ok(verificar("--pessoa", "tiago.prado@nimbus.dev", "--time", "plataforma", "--cargo", "engenheiro-de-software", "--nivel", "senior") == 0, "verificador do Tiago = 0")
            antes = estado("tiago.prado@nimbus.dev")
            r = responder(p["pedido_id"], pend["id"], {"aprovado": True})
            ok(r.status_code == 409, "segunda resposta recebe 409")
            ok(estado("tiago.prado@nimbus.dev") == antes, "nada muda após a segunda resposta")

        if ate >= 8:
            print("\nPasso 8: falhas + Renata")
            CLIENTE.post(f"{SIS}/admin/falhas", json={"chat": {"modo": "indisponivel", "vezes": 3}, "nuvem": {"modo": "grava_e_falha", "vezes": 1}})
            p = abrir("Admissão da Renata Duarte, analista de produto júnior no time de Pagamentos.")
            ok(p.get("situacao") == "concluido", "conclui apesar das falhas")
            ok(verificar("--pessoa", "renata.duarte@nimbus.dev", "--time", "pagamentos", "--cargo", "analista-de-produto", "--nivel", "junior") == 0, "verificador da Renata = 0")
            e = estado("renata.duarte@nimbus.dev")
            ok(all(c["registros"] == 1 for c in e["canais"]) and all(x["atribuicoes"] == 1 for x in e["papeis_nuvem"]), "um registro por canal e uma atribuição por papel")
            ok(not any(c["efeito"] == "duplicado" for c in registro()), "nenhuma chamada com efeito duplicado")

        if ate >= 9:
            print("\nPasso 9: desligamento do Marcos")
            CLIENTE.post(f"{SIS}/admin/falhas", json={"chat": {"modo": "nenhum"}, "nuvem": {"modo": "nenhum"}})
            p = abrir("Desligamento do Marcos Vieira, último dia 30/04.")
            ok(p.get("situacao") == "concluido", "conclui")
            ok(verificar("--pessoa", "marcos.vieira@nimbus.dev", "--desligado") == 0, "verificador do Marcos --desligado = 0")
            ok(verificar("--pessoa", "priscila.alencar@nimbus.dev", "--time", "dados", "--cargo", "engenheiro-de-dados", "--nivel", "pleno") == 0, "Priscila intacta")

        if ate >= 10:
            print("\nPasso 10: desligamento da Priscila com e-mail fora")
            CLIENTE.post(f"{SIS}/admin/falhas", json={"email": {"modo": "indisponivel", "vezes": 2}})
            p = abrir("Desligamento da Priscila Alencar.")
            ok(p.get("situacao") == "concluido", "conclui")
            ok(verificar("--pessoa", "priscila.alencar@nimbus.dev", "--desligado") == 0, "verificador da Priscila --desligado = 0")

        if ate >= 11 and "tiago" in ids:
            print("\nPasso 11: trilha do Tiago")
            trilha = CLIENTE.get(f"{API}/pedidos/{ids['tiago']}/trilha").json()
            etapas = [t["etapa"] for t in trilha]
            ok("pedido_estruturado" in etapas, "trilha tem o pedido estruturado")
            ok("decisao_gestor" in etapas, "trilha tem a decisão do gestor")
            chamadas = [t for t in trilha if t["etapa"] == "chamada_sistema"]
            ok(bool(chamadas) and all("status" in c["detalhe"] and "resultado" in c["detalhe"] for c in chamadas), "trilha tem chamadas com resultado")
            log = RAIZ / "var" / "diretorio-consultas.log"
            ok(log.exists() and log.stat().st_size > 0, "diretorio-consultas.log tem consultas")
    finally:
        parar_api(api)

    print("\n" + ("TUDO CERTO" if not falhas else f"{len(falhas)} FALHA(S):\n- " + "\n- ".join(falhas)))
    sys.exit(1 if falhas else 0)


if __name__ == "__main__":
    main()
