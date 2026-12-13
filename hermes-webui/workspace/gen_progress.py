import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates
from datetime import datetime

TARGET = 334
# Estado observado: bulk completado (no quedan entradas pendientes en el ciclo actual)
done = TARGET

fig, ax = plt.subplots(figsize=(9, 5), dpi=110)
# Sin serie temporal real en el log actual (contenedor reiniciado, replicas previas purgadas):
# se muestra el punto de estado de completado, no una curva inventada.
ax.scatter([1], [done], s=70, color="#1f77b4", zorder=5, label=f"Estado actual: {done}/{TARGET}")
ax.axhline(TARGET, color="#d62728", linestyle="--", linewidth=1.2, label=f"Objetivo ({TARGET})")
ax.set_ylim(0, TARGET * 1.08)
ax.set_xlim(0, 2)
ax.set_xticks([])
ax.set_xlabel("Tiempo transcurrido del bulk (hh:mm) — serie no disponible en logs actuales")
ax.set_ylabel("Entradas completadas")
ax.set_title("Reelaboración editorial – qwen3.8-35b-a3b (ninfer)", fontweight="bold")
pct = 100.0
ax.text(1, done, f" {pct:.0f}%  ·  BULK COMPLETADO", va="center", ha="left", fontsize=12, color="#1f77b4", fontweight="bold")
ax.text(0.97, TARGET * 1.04, f"{TARGET} completadas (objetivo)", color="#d62728", fontsize=9, ha="right")
ax.legend(loc="lower right", fontsize=9)
ax.grid(axis="y", alpha=0.3)
plt.tight_layout()
plt.savefig("wp_bulk_progress.png", bbox_inches="tight")
print("saved", "wp_bulk_progress.png")
