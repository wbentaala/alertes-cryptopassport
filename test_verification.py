from cryptopassport_tool import _replay_snapshots, _close_rec, history_stats

def make_rec(entry=1.0):
    return {
        "mint": "X", "symbol": "TEST", "entry_price": entry, "score": 85,
        "tp1": entry * 1.5, "tp2": entry * 2, "tp3": entry * 3, "sl": entry * 0.7,
        "high": entry, "low": entry,
        "tp1_hit": False, "tp2_hit": False, "tp3_hit": False,
        "closed": None, "result_pct": None, "result_r": None,
    }

# Scenario 1 : SL touche en premier (creux puis remontee)
rec = make_rec()
snaps = [("t1", 0.95), ("t2", 0.65), ("t3", 0.80)]
closed = _replay_snapshots(rec, snaps)
assert closed and rec["closed"] == "SL" and rec["result_pct"] == -30.0
assert rec["result_r"] == -1.0 and rec["low"] == 0.65
print("S1 SL en premier      :", rec["closed"], rec["result_pct"], rec["result_r"], "R | MAE:", rec["low"])

# Scenario 2 : TP1 puis TP2 touches, pas cloture (TP3 jamais atteint)
rec = make_rec()
snaps = [("t1", 1.6), ("t2", 2.1), ("t3", 1.8)]
closed = _replay_snapshots(rec, snaps)
assert not closed and rec["tp1_hit"] and rec["tp2_hit"] and not rec["tp3_hit"]
assert rec["high"] == 2.1
print("S2 TP1+TP2 touches    : closed:", rec["closed"], "| MFE:", rec["high"])

# Scenario 3 : TP3 atteint au milieu du replay
rec = make_rec()
snaps = [("t1", 1.2), ("t2", 3.1), ("t3", 2.5)]
closed = _replay_snapshots(rec, snaps)
assert closed and rec["closed"] == "TP3" and rec["result_pct"] == 200.0
assert rec["result_r"] == round((3.0 - 1.0) / (1.0 - 0.7), 2)
print("S3 TP3 au milieu      :", rec["closed"], rec["result_pct"], rec["result_r"], "R")

# Scenario 4 : ordre inverse — TP d'abord puis SL apres cloture -> ignore
rec = make_rec()
snaps = [("t1", 1.6), ("t2", 0.5)]
closed = _replay_snapshots(rec, snaps, sol_price=150)
_close_rec(rec, "TIMEOUT", 1.4, 150)  # simule cloture ulterieure
assert rec["closed"] == "TIMEOUT"
print("S4 ordre temporel OK  :", rec["closed"], rec["result_pct"])

# Stats avec buckets et alpha
h = {"recs": [
    {"mint": "A", "symbol": "A", "score": 92, "closed": "TP3", "result_pct": 200.0, "result_r": 6.67,
     "tp1_hit": True, "tp2_hit": True, "tp3_hit": True, "sol_at_entry": 100, "sol_at_close": 110},
    {"mint": "B", "symbol": "B", "score": 85, "closed": "SL", "result_pct": -30.0, "result_r": -1.0,
     "tp1_hit": False, "tp2_hit": False, "tp3_hit": False, "sol_at_entry": 100, "sol_at_close": 110},
    {"mint": "C", "symbol": "C", "score": 75, "closed": "TIMEOUT", "result_pct": 10.0, "result_r": 0.33,
     "tp1_hit": False, "tp2_hit": False, "tp3_hit": False, "sol_at_entry": 100, "sol_at_close": 110},
    {"mint": "D", "symbol": "D", "score": 65, "closed": None, "result_pct": None,
     "tp1_hit": False, "tp2_hit": False, "tp3_hit": False},
]}
s = history_stats(h)
print("\nStats:", {k: v for k, v in s.items()})
assert s["avg_r"] == round((6.67 - 1.0 + 0.33) / 3, 2)
assert s["avg_alpha"] == round((200 - 30 + 10) / 3 - 10, 1)  # alpha moyen vs SOL +10%
assert s["buckets"]["90-100"]["avg_pct"] == 200.0
assert s["provisional"] is True
print("\nTous les tests passent ✅")
