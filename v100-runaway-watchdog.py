#!/usr/bin/env python3
"""v100-runaway-watchdog.py — mata una generacion ninfer huérfana en la V100.

Sintoma que ataca: la V100 queda al 100% de utilidad quemando (generando calor
"sin sentido") porque una generacion se quedo en curso sin cliente. ninfer solo
aborta si el cliente se desconecta; si la conexion TCP ya murio pero el motor
no la detecto, la GPU sigue computando hasta agotar tokens.

Regla: si la GPU lleva N muestras consecutivas con UTIL >= UMBRAL y CERO
conexiones TCP ESTABLISHED a :8090, la generacion es huérfana -> restart del
servicio ninfer (mata el motor y relanza limpio). Con cliente conectado o util
baja, jamas actua (no derriba generaciones legitimas).

Diseñado para correr como servicio systemd (root), con loop interno.
"""
import logging
import socket
import subprocess
import sys
import time

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("v100-runaway")

PORT = 8090
UTIL_THRESHOLD = 40.0        # % GPU nominal por debajo del cual se considera ociosa
STREAK_TRIGGER = 4           # muestras consecutivas (30 s c/u) antes de matar -> ~2 min
INTERVAL = 30.0
COOLDOWN = 180.0             # segundos sin re-actuar tras un restart
SERVICE = "ninfer-serve.service"


def gpu_util():
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=utilization.gpu", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=10)
        return float(out.stdout.strip().split("\n")[0])
    except Exception as e:
        log.warning("nvidia-smi: %s", e)
        return 0.0


def established_to(port):
    """Numero de conexiones TCP ESTABLISHED cuyo puerto local o remoto == port."""
    n = 0
    try:
        out = subprocess.run(
            ["ss", "-tnH", "state", "established"],
            capture_output=True, text=True, timeout=10)
        for line in out.stdout.splitlines():
            # ss -tnH: Recv-Q(0) Send-Q(1) Local(2) Peer(3)
            fields = line.split()
            if len(fields) < 4:
                continue
            for a in (fields[2], fields[3]):
                p = a.rsplit(":", 1)[-1]
                if p.isdigit() and int(p) == port:
                    n += 1
                    break
    except Exception as e:
        log.warning("ss: %s", e)
    return n


def main():
    streak = 0
    last_action = 0.0
    log.info("watchdog arrancado: mata ninfer si GPU>=%.0f%% sin cliente en :%d "
             "durante %d muestras (~%ds)",
             UTIL_THRESHOLD, PORT, STREAK_TRIGGER, STREAK_TRIGGER * INTERVAL)
    while True:
        util = gpu_util()
        conns = established_to(PORT)
        now = time.time()
        if util >= UTIL_THRESHOLD and conns == 0 and now - last_action >= COOLDOWN:
            streak += 1
            log.warning("GPU %.0f%% SIN cliente en :%d (muestra %d/%d) — generacion huerfana?",
                        util, PORT, streak, STREAK_TRIGGER)
        else:
            if streak:
                log.info("condicion despejada (util=%s conns=%d)", util, conns)
            streak = 0
        if streak >= STREAK_TRIGGER:
            log.error("generacion huerfana confirmada (GPU %.0f%% sin cliente): "
                      "restart %s", util, SERVICE)
            r = subprocess.run(["systemctl", "restart", SERVICE],
                               capture_output=True, text=True, timeout=120)
            if r.returncode == 0:
                log.warning("ninfer reiniciado: generacion huerfana abortada, " 
                            "VRAM liberada y relanzado limpio")
            else:
                log.error("restart ninfer fallo rc=%d: %s", r.returncode, r.stderr.strip())
            streak = 0
            last_action = time.time()
        time.sleep(INTERVAL)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
