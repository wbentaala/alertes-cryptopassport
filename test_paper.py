from cryptopassport_tool import new_paper, paper_step, paper_pnl, paper_close_at


def make_rec():
    return {"mint": "X", "symbol": "TEST", "entry_price": 1.0,
            "tp1": 1.18, "tp2": 1.38, "tp3": 1.80, "sl": 0.80,
            "paper": new_paper(1.0)}


# S1 : plan complet — 3 tranches remplies, TP1/TP2/TP3 touches
rec = make_rec()
for p in [1.0, 0.90, 0.85, 1.25, 1.45, 2.0]:
    paper_step(rec, p)
# unites : 0.5/1.0 + 0.3/0.94 + 0.2/0.88 = 1.04642 ; prix moyen ~0.9556 (-4.4%)
# TP1 : 30% de 1.04642 a 1.18 = 0.37045 | TP2 : 40% du reste (0.73249) a 1.38 = 0.40434
# TP3 : solde (0.42815) a 1.80 = 0.79110 | total 1.56587 -> +56.6%
pnl = paper_pnl(rec)
assert rec["paper"]["closed"] == "EXIT", rec["paper"]
assert abs(pnl - 56.6) < 0.5, pnl
print(f"S1 plan complet EXIT   : {pnl:+.1f}%  (attendu ~+56.6%)  OK")

# S2 : crash — 3 tranches remplies puis SL
rec = make_rec()
for p in [1.0, 0.90, 0.75]:
    paper_step(rec, p)
pnl = paper_pnl(rec)
# B2@0.94, B3@0.88 -> 1.04642 unites ; SL 0.80 : 1.04642*0.8 = 0.83714 -> -16.3%
assert rec["paper"]["closed"] == "SL"
assert abs(pnl - (-16.3)) < 0.3, pnl
print(f"S2 crash avec SL       : {pnl:+.1f}%  (attendu ~-16.3%)  OK")

# S3 : TP1 puis crash — profit partiel + DCA dans la descente
rec = make_rec()
for p in [1.0, 1.25, 0.7]:
    paper_step(rec, p)
pnl = paper_pnl(rec)
# TP1 : 30% de 0.5 a 1.18 -> 0.177 ; puis B2/B3 remplis (1.04642 total... 0.35+0.54642)
# units = 0.35 + 0.31915 + 0.22727 = 0.89642 ; SL 0.8 : 0.71714 ; cash_out 0.89414 -> -10.6%
assert rec["paper"]["closed"] == "SL"
assert abs(pnl - (-10.6)) < 0.3, pnl
print(f"S3 TP1 puis SL+DCA     : {pnl:+.1f}%  (attendu ~-10.6%)  OK")

# S4 : idempotence
rec = make_rec()
for p in [1.0, 0.90, 1.25, 1.45, 2.0]:
    paper_step(rec, p)
snap1 = dict(rec["paper"])
for p in [1.0, 0.90, 1.25, 1.45, 2.0]:
    paper_step(rec, p)
assert rec["paper"] == snap1, "le replay a modifie l'etat !"
print("S4 idempotence         : OK")

# S5 : timeout — seul B1 rempli (0.95 n'atteint pas la limite B2 a 0.94)
rec = make_rec()
for p in [1.0, 0.96]:
    paper_step(rec, p)
paper_close_at(rec, 0.92, "TIMEOUT")
pnl = paper_pnl(rec)
assert rec["paper"]["closed"] == "TIMEOUT"
assert abs(pnl - (-8.0)) < 0.3, pnl
print(f"S5 timeout             : {pnl:+.1f}%  (attendu ~-8.0%)  OK")

print("\nTous les tests paper trading passent ✅")
