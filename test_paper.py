from cryptopassport_tool import new_paper, paper_step, paper_pnl, paper_close_at


def make_rec():
    return {"mint": "X", "symbol": "TEST", "entry_price": 1.0,
            "tp1": 1.18, "tp2": 1.38, "tp3": 1.80, "sl": 0.80,
            "paper": new_paper(1.0)}


# S1 : plan complet — 3 tranches, TP1/TP2/TP3, le suiveur ne gene pas
rec = make_rec()
for p in [1.0, 0.90, 0.85, 1.25, 1.45, 2.0]:
    paper_step(rec, p)
pnl = paper_pnl(rec)
assert rec["paper"]["closed"] == "EXIT", rec["paper"]
assert abs(pnl - 56.6) < 0.5, pnl
print(f"S1 plan complet EXIT   : {pnl:+.1f}%  (attendu ~+56.6%)  OK")

# S2 : crash sans TP1 — SL fixe -20%
rec = make_rec()
for p in [1.0, 0.90, 0.75]:
    paper_step(rec, p)
pnl = paper_pnl(rec)
assert rec["paper"]["closed"] == "SL"
assert abs(pnl - (-16.3)) < 0.3, pnl
print(f"S2 crash sans TP1      : {pnl:+.1f}%  (attendu ~-16.3%)  OK")

# S3 : TP1 puis crash — le suiveur sort AU-DESSUS du SL fixe
rec = make_rec()
for p in [1.0, 1.25, 0.7]:
    paper_step(rec, p)
pnl = paper_pnl(rec)
# TP1 vendu a 1.18 (0.177) ; suiveur = max(0.80, 1.25*0.85=1.0625) -> sortie a 1.0625
# sur 0.89642 unites = 0.95245 ; total 1.12945 -> +12.9% (au lieu de -10.6% fixe)
assert rec["paper"]["closed"] == "TRAIL"
assert abs(pnl - 12.9) < 0.4, pnl
print(f"S3 TP1 puis crash      : {pnl:+.1f}%  TRAIL (attendu ~+12.9%)  OK")

# S3b : le suiveur verrouille les gains dans une vraie montee puis rechute
rec = make_rec()
for p in [1.0, 1.25, 1.45, 1.30, 1.20]:
    paper_step(rec, p)
pnl = paper_pnl(rec)
# TP1 0.177 + TP2 0.1932 + suiveur a 1.45*0.85=1.2325 sur 0.21 unites = 0.2588
# total 0.629 sur cash_in 0.5 (B1 seul rempli) -> +25.8%
assert rec["paper"]["closed"] == "TRAIL"
assert abs(pnl - 25.8) < 0.4, pnl
print(f"S3b montee puis rechute: {pnl:+.1f}%  TRAIL (attendu ~+25.8%)  OK")

# S4 : idempotence
rec = make_rec()
for p in [1.0, 0.90, 1.25, 1.45, 2.0]:
    paper_step(rec, p)
snap1 = dict(rec["paper"])
for p in [1.0, 0.90, 1.25, 1.45, 2.0]:
    paper_step(rec, p)
assert rec["paper"] == snap1, "le replay a modifie l'etat !"
print("S4 idempotence         : OK")

# S5 : timeout — seul B1 rempli
rec = make_rec()
for p in [1.0, 0.96]:
    paper_step(rec, p)
paper_close_at(rec, 0.92, "TIMEOUT")
pnl = paper_pnl(rec)
assert rec["paper"]["closed"] == "TIMEOUT"
assert abs(pnl - (-8.0)) < 0.3, pnl
print(f"S5 timeout             : {pnl:+.1f}%  (attendu ~-8.0%)  OK")

print("\nTous les tests paper trading passent ✅")
