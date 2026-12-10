# -*- coding: utf-8 -*-
"""Riceve i frame a colori dalla OpenMV (USB) e li analizza con targets_opencv.py.

Serve nella stessa cartella: targets_opencv.py e raspberry_link.py
    pip install opencv-python numpy pyserial

Uso:
    python target_checker.py --list                       # elenca le porte seriali
    python target_checker.py --port /dev/cu.usbmodemXXXX  # frame in diretta dalla OpenMV
    python target_checker.py                              # porta cercata da sola
    python target_checker.py --folder frames              # test SENZA camera, su JPEG salvati
    python target_checker.py --port ... --no-gui          # senza finestra (Raspberry)

Tasti nella finestra (la finestra deve avere il focus!):
    s = START   x = STOP   n = SNAP (un frame subito)   t = STATUS   q = esci
Con --no-gui i comandi si scrivono nel terminale: start, stop, status, snap, q
"""
import argparse
import glob
import os
import sys
import threading
import time
from datetime import datetime

import cv2
import numpy as np

import targets_opencv as T

MIN_COLORI_DISTINTI = 2    # un vero bersaglio ha almeno 2 colori diversi negli anelli
OUT_DIR = "frames"
ATTESA_RISPOSTA = 2.0      # secondi prima di avvisare che la camera non risponde


# ---------------------------------------------------------------- analisi
def analizza(img_bgr):
    """Ritorna (risultato, immagine annotata)."""
    img_bgr = T.bilancia_bianco(img_bgr)
    img_hsv = cv2.cvtColor(img_bgr, cv2.COLOR_BGR2HSV)
    h, w = img_bgr.shape[:2]

    def get_hsv(x, y):
        x = max(0, min(w - 1, x))
        y = max(0, min(h - 1, y))
        return img_hsv[y, x]

    out = img_bgr.copy()
    t = T.trova_target_opencv(img_bgr, img_hsv)
    if t is None:
        cv2.putText(out, "NON TARGET (nessun cerchio)", (20, 35),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.8, (0, 0, 255), 2)
        return {"target": False, "motivo": "nessun cerchio"}, out

    cx, cy, R = t
    anelli, medie = T.leggi_anelli_con_medie(get_hsv, cx, cy, R)
    punti = T.punteggio(anelli)
    ripetuti = T.verifica_anelli_consecutivi(anelli)
    distinti = len(set(anelli))
    is_target = distinti >= MIN_COLORI_DISTINTI

    col = (0, 255, 0) if is_target else (0, 165, 255)
    cv2.circle(out, (int(cx), int(cy)), int(R), col, 2)
    cv2.circle(out, (int(cx), int(cy)), 3, (0, 0, 255), -1)
    cv2.putText(out, "TARGET" if is_target else "NON TARGET (colori uniformi)",
                (20, 35), cv2.FONT_HERSHEY_SIMPLEX, 0.8, col, 2)
    cv2.putText(out, "Punteggio: %d" % punti, (20, 70),
                cv2.FONT_HERSHEY_SIMPLEX, 0.7, col, 2)

    for i, (nome, (hh, ss, vv)) in enumerate(zip(anelli, medie), 1):
        testo = "%d) %-7s H%5.1f S%5.1f V%5.1f" % (i, nome, hh, ss, vv)
        y = 100 + 22 * (i - 1)
        cv2.putText(out, testo, (20, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (0, 0, 0), 3)
        cv2.putText(out, testo, (20, y), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1)
    if ripetuti:
        cv2.putText(out, "Consecutivi: " + ", ".join(ripetuti), (20, 100 + 22 * 5 + 5),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 255), 2)

    return {"target": is_target, "centro": (round(cx), round(cy)), "raggio": round(R),
            "anelli": anelli, "medie": medie, "punteggio": punti, "ripetuti": ripetuti}, out


def riassunto(nome, r):
    if "anelli" not in r:
        return "%s -> NON TARGET (%s)" % (nome, r.get("motivo", "colori uniformi"))
    righe = "\n".join(
        "    Anello %d: %-7s H=%6.1f S=%6.1f V=%6.1f" % (i, n, h, s, v)
        for i, (n, (h, s, v)) in enumerate(zip(r["anelli"], r["medie"]), 1))
    esito = "TARGET" if r["target"] else "NON TARGET (colori uniformi)"
    return "%s -> %s  punteggio=%d  consecutivi=%s  centro=%s R=%d\n%s" % (
        nome, esito, r["punteggio"], r["ripetuti"] or "-", r["centro"], r["raggio"], righe)


# ------------------------------------------------------------ modo cartella
def modo_cartella(cartella, show):
    files = sorted(glob.glob(os.path.join(cartella, "*.jpg")) +
                   glob.glob(os.path.join(cartella, "*.png")))
    files = [f for f in files if "_annotato" not in f]
    if not files:
        print("Nessuna immagine in", cartella)
        return
    out_dir = os.path.join(cartella, "annotati")
    os.makedirs(out_dir, exist_ok=True)
    n_target = 0
    for f in files:
        img = cv2.imread(f)
        if img is None:
            print(f, "-> impossibile leggere")
            continue
        r, ann = analizza(img)
        n_target += r["target"]
        print(riassunto(os.path.basename(f), r))
        cv2.imwrite(os.path.join(out_dir, os.path.basename(f)), ann)
        if show:
            cv2.imshow("target_checker", ann)
            if cv2.waitKey(0) & 0xFF == ord("q"):
                break
    print("\n%d immagini, %d target. Immagini annotate in %s" % (len(files), n_target, out_dir))
    cv2.destroyAllWindows()


# ------------------------------------------------------------- modo seriale
def trova_porta():
    import serial.tools.list_ports as lp
    for p in lp.comports():
        desc = ("%s %s" % (p.description or "", p.manufacturer or "")).lower()
        if "openmv" in desc or (p.vid, p.pid) == (0x1209, 0xABD1):
            return p.device
    return None


def elenca_porte():
    import serial.tools.list_ports as lp
    for p in lp.comports():
        print("%-28s %s  (vid=%s pid=%s)" % (p.device, p.description, p.vid, p.pid))


def gestisci_frame(payload):
    os.makedirs(OUT_DIR, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    raw_path = os.path.join(OUT_DIR, "frame_%s.jpg" % stamp)
    with open(raw_path, "wb") as f:
        f.write(payload)
    img = cv2.imdecode(np.frombuffer(payload, np.uint8), cv2.IMREAD_COLOR)
    if img is None:
        print("FRAME corrotto (%d byte), scartato" % len(payload))
        return None
    r, ann = analizza(img)
    cv2.imwrite(os.path.join(OUT_DIR, "frame_%s_annotato.jpg" % stamp), ann)
    print("FRAME", riassunto(os.path.basename(raw_path), r))
    return ann


AVVISO = """ATTENZIONE: nessuna risposta dalla camera al comando %s.
Controlla:
 - OpenMV IDE e' chiuso? (occupa la stessa porta)
 - lo script USB e' salvato sulla camera come main.py ed e' partito? (3 lampi blu all'avvio;
   poi LED verde che lampeggia = attivo, lampo blu ogni secondo = fermo;
   LED rosso che lampeggia = errore, il testo arriva qui come LOG)
 - la porta e' quella giusta? (python target_checker.py --list)
 - se usi la finestra: deve avere il focus per leggere i tasti"""


def modo_seriale(porta, gui):
    from raspberry_link import OpenMVLink, T_RESULT, T_STATUS, T_FRAME, T_LOG
    link = OpenMVLink(porta)
    pending = {}

    def invia(cmd):
        cmd = cmd.lower()
        link.command(cmd)
        pending[cmd] = time.time()
        print("-> inviato", cmd.upper())

    print("Collegato a", porta)
    invia("status")

    stop_evt = threading.Event()
    if not gui:
        def tastiera():
            for line in sys.stdin:
                c = line.strip().lower()
                if c in ("q", "quit", "exit"):
                    stop_evt.set()
                    return
                if c in ("start", "stop", "status", "snap"):
                    invia(c)
        threading.Thread(target=tastiera, daemon=True).start()
        print("Comandi: start, stop, status, snap, q")
    else:
        base = np.zeros((240, 640, 3), np.uint8)
        cv2.putText(base, "s=START x=STOP n=SNAP t=STATUS q=esci", (20, 120),
                    cv2.FONT_HERSHEY_SIMPLEX, 0.7, (255, 255, 255), 2)
        cv2.imshow("target_checker", base)

    while not stop_evt.is_set():
        msg = link.poll()
        if msg is not None:
            t, payload = msg
            if t == T_RESULT:
                print("FACCINA:", payload.decode(errors="replace"))
            elif t == T_STATUS:
                print("STATO:", payload.decode(errors="replace"))
                pending.clear()
            elif t == T_LOG:
                print("LOG:", payload.decode(errors="replace"))
            elif t == T_FRAME:
                pending.pop("snap", None)
                ann = gestisci_frame(payload)
                if gui and ann is not None:
                    cv2.imshow("target_checker", ann)
        now = time.time()
        for c, t0 in list(pending.items()):
            if now - t0 > ATTESA_RISPOSTA:
                print(AVVISO % c.upper())
                del pending[c]
        if gui:
            k = cv2.waitKey(1) & 0xFF
            if k == ord("q"):
                break
            elif k == ord("s"):
                invia("start")
            elif k == ord("x"):
                invia("stop")
            elif k == ord("n"):
                invia("snap")
            elif k == ord("t"):
                invia("status")
    link.ser.close()
    cv2.destroyAllWindows()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", help="porta seriale della OpenMV")
    ap.add_argument("--folder", help="analizza i JPEG di una cartella (senza camera)")
    ap.add_argument("--show", action="store_true", help="con --folder: mostra ogni immagine (q = esci)")
    ap.add_argument("--no-gui", action="store_true", help="niente finestra (comandi da terminale)")
    ap.add_argument("--list", action="store_true", help="elenca le porte seriali ed esci")
    a = ap.parse_args()

    if a.list:
        elenca_porte()
        return
    if a.folder:
        modo_cartella(a.folder, a.show)
        return
    porta = a.port or trova_porta()
    if not porta:
        print("Porta OpenMV non trovata. Porte disponibili:")
        elenca_porte()
        print("Rilancia con --port NOME_PORTA")
        return
    modo_seriale(porta, gui=not a.no_gui)


if __name__ == "__main__":
    main()
