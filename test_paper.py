from cryptopassport_tool import new_paper, paper_step, paper_pnl, paper_close_at


def make_rec():
    return {"mint": "X", "symbol": "TEST", "entry_price": 1.0,
            "tp1": 1.5, "tp2": 2.0, "tp3": 3.0, "sl": 0.7,
            "paper": new_paper(1.0)}


# S1 : tout se passe bien — 3 tranches remplies, TP1/TP2/TP3 touchés
rec = make_rec()
for p in [1.0, 0.85, 0.75, 1.6, 2.2, 3.5]:
    paper_step(rec, p)
# unites : 0.5/1.0 + 0.3/0.9 + 0.2/0.8 = 1.08333 ; prix moyen = 0.9231
# TP1 : vend 30% a 1.5 -> 0.4875 | TP2 : 40% du reste a 2.0 -> 0.6067
# TP3 : solde (0.455) a 3.0 -> 1.365 | total 2.4592 -> +145.9%
pnl = paper_pnl(rec)
assert rec["paper"]["closed"] == "EXIT", rec["paper"]
assert abs(pnl - 145.9) < 0.5, pnl
print(f"S1 plan complet EXIT   : {pnl:+.1f}%  (attendu ~+145.9%)  OK")

# S2 : crash direct — 3 tranches remplies puis SL
rec = make_rec()
for p in [1.0, 0.75, 0.65]:
    paper_step(rec, p)
pnl = paper_pnl(rec)
# cash_out = 1.08333 * 0.7 = 0.75833 -> -24.2% (le DCA ameliore le -30%)
assert rec["paper"]["closed"] == "SL"
assert abs(pnl - (-24.2)) < 0.3, pnl
print(f"S2 crash avec SL       : {pnl:+.1f}%  (attendu ~-24.2%)  OK")

# S3 : TP1 puis crash — profit partiel + DCA dans la descente, SL sur le reste
rec = make_rec()
for p in [1.0, 1.6, 0.6]:
    paper_step(rec, p)
pnl = paper_pnl(rec)
# TP1 : vend 30% de 0.5 unites a 1.5 -> 0.225 | puis B2 (0.9) et B3 (0.8) se
# remplissent dans la chute -> 1.0833 unites, SL : tout vendu a 0.7 -> 0.6533
# cash_out = 0.8783 / cash_in 1.0 -> -12.2% (bien mieux que -30% sans plan)
assert rec["paper"]["closed"] == "SL"
assert abs(pnl - (-12.2)) < 0.3, pnl
print(f"S3 TP1 puis SL+DCA     : {pnl:+.1f}%  (attendu ~-12.2%)  OK")

# S4 : idempotence — rejouer la meme serie ne compte rien en double
rec = make_rec()
for p in [1.0, 0.85, 1.6, 2.2, 3.5]:
    paper_step(rec, p)
snap1 = dict(rec["paper"])
for p in [1.0, 0.85, 1.6, 2.2, 3.5]:
    paper_step(rec, p)
assert rec["paper"] == snap1, "le replay a modifie l'etat !"
print("S4 idempotence         : OK")

# S5 : timeout — seul B1 rempli (0.95 n'atteint pas la limite B2 a 0.90)
rec = make_rec()
for p in [1.0, 0.95]:
    paper_step(rec, p)
paper_close_at(rec, 0.9, "TIMEOUT")
pnl = paper_pnl(rec)
# B1 : 0.5 unites a 1.0, cash_in 0.5 ; sortie 0.5*0.9 = 0.45 -> -10%
assert rec["paper"]["closed"] == "TIMEOUT"
assert abs(pnl - (-10.0)) < 0.3, pnl
print(f"S5 timeout             : {pnl:+.1f}%  (attendu ~-10.0%)  OK")

print("\nTous les tests paper trading passent ✅")
