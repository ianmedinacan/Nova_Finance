"""Corre todas las pruebas: python tests/run_all.py

Cada archivo es un script independiente (usa mercados, Banxico y Telegram falsos; no gasta API).
Algunas pruebas intentan conectarse a internet y siguen si no hay red.
"""
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
tests = sorted(HERE.glob("test_*.py"))
failed = []
t0 = time.time()
for t in tests:
    start = time.time()
    r = subprocess.run([sys.executable, str(t)], capture_output=True, text=True, cwd=HERE)
    ok = r.returncode == 0
    print(f"{'✓' if ok else '✗'} {t.name:<24} {time.time() - start:5.1f}s")
    if not ok:
        failed.append(t.name)
        print("\n".join(("    " + x) for x in (r.stdout + r.stderr).strip().splitlines()[-15:]))
print(f"\n{len(tests) - len(failed)}/{len(tests)} suites OK en {time.time() - t0:.0f}s")
sys.exit(1 if failed else 0)
